"""Measure external crates in the locked, offline Android Cargo metadata graph."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tomllib

from .worker_installed_inputs import tree_digest


def measure_crates(metadata, cargo_home):
    packages = {package["id"]: package for package in metadata["packages"]}
    nodes = metadata["resolve"]["nodes"]
    root_id = metadata["resolve"]["root"]
    if root_id is None or sum(node["id"] == root_id for node in nodes) != 1:
        raise ValueError("Missing or ambiguous root package")
    registry = (cargo_home / "registry/src").resolve()
    records = []
    for node in nodes:
        package = packages[node["id"]]
        if node["id"] == root_id:
            root = [package["name"], package["version"], sorted(node["features"]),
                    sorted(node["dependencies"])]
            continue
        path = Path(package["manifest_path"]).resolve(strict=True)
        if (package["source"] != "registry+https://github.com/rust-lang/crates.io-index"
                or path.name != "Cargo.toml" or not path.is_relative_to(registry)):
            raise ValueError("Unmeasured dependency source")
        records.append((node["id"], sorted(node["features"]), sorted(node["dependencies"]),
                        tree_digest(path.parent)))
    if not records:
        raise ValueError("No external crates measured")
    data = json.dumps([root, sorted(records)], separators=(",", ":")).encode()
    inventory = [
        {"name": packages[key]["name"], "version": packages[key]["version"],
         "id": key, "features": features, "dependencies": dependencies, "tree_sha256": digest}
        for key, features, dependencies, digest in sorted(records)
    ]
    return {"external_crates": len(records), "sha256": hashlib.sha256(data).hexdigest(),
            "root": root, "packages": inventory}


def compare_crate_archive(source, archive, checksum):
    """Compare regular files to the locked archive without extracting it."""
    expected = {}
    with archive.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != checksum:
            raise ValueError("Cargo archive checksum mismatch")
        stream.seek(0)
        with tarfile.open(fileobj=stream, mode="r|gz") as members:
            for member in members:
                if member.isdir():
                    continue
                path = Path(member.name)
                if (not member.isfile() or path.is_absolute() or ".." in path.parts
                        or len(path.parts) < 2 or path.parts[0] != source.name):
                    raise ValueError("Unexpected Cargo archive entry")
                name = path.relative_to(source.name).as_posix()
                if name in expected:
                    raise ValueError("Duplicate Cargo archive entry")
                with members.extractfile(member) as content:
                    expected[name] = hashlib.file_digest(content, "sha256").hexdigest()

    differences = []
    for path in sorted(source.rglob("*")):
        name = path.relative_to(source).as_posix()
        if path.is_symlink():
            raise ValueError("Unsupported Cargo source link")
        if path.is_dir():
            continue
        if not path.is_file():
            raise ValueError("Unsupported Cargo source entry")
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        original = expected.pop(name, None)
        if original != digest:
            differences.append([name, "added" if original is None else "modified", digest])
    differences.extend([name, "missing", None] for name in sorted(expected))
    return differences


TAURI_2_12_7_ARCHIVE = "30fbfbb9dc9a2697b0e96d909ddc295fb18d2d82a58ed542ab8d9eba2edbe6da"
TAURI_GENERATED_OUTPUTS = {
    "mobile/android/build/intermediates/incremental/debug/packageDebugResources/compile-file-map.properties",
    "mobile/android/build/kotlin/compileDebugKotlin/cacheable/last-build.bin",
}


def comparison_digest(measurement, package_id, source, checksum, differences):
    added = {path for path, status, _ in differences if status == "added"}
    masked = TAURI_GENERATED_OUTPUTS & added if checksum == TAURI_2_12_7_ARCHIVE else set()
    normalized_tree = tree_digest(source, diagnostic_output_paths=masked)
    records = [
        [p["id"], p["features"], p["dependencies"],
         normalized_tree if p["id"] == package_id else p["tree_sha256"]]
        for p in measurement["packages"]
    ]
    if sum(record[0] == package_id for record in records) != 1:
        raise ValueError("Missing or ambiguous measured Tauri crate")
    data = json.dumps([measurement["root"], sorted(records)], separators=(",", ":")).encode()
    return hashlib.sha256(data).hexdigest()


def report_tauri_sources(metadata, cargo_home, measurement):
    lock = tomllib.loads(Path("remote_worker_gui/src-tauri/Cargo.lock").read_text())
    for package in metadata["packages"]:
        if package["name"] != "tauri":
            continue
        pin, = [entry for entry in lock["package"]
                if all(entry.get(k) == package[k] for k in ("name", "version", "source"))]
        source = Path(package["manifest_path"]).resolve(strict=True).parent
        registry = (cargo_home / "registry/src").resolve(strict=True)
        index, directory = source.relative_to(registry).parts
        archive = cargo_home / "registry/cache" / index / (directory + ".crate")
        differences = compare_crate_archive(source, archive, pin["checksum"])
        digest = comparison_digest(measurement, package["id"], source, pin["checksum"], differences)
        print(json.dumps({"android_cargo_comparison_sha256": digest, "tauri_package_id": package["id"]}))
        for difference in differences:
            print(json.dumps({"tauri_source_difference": difference}))
        print(json.dumps({"tauri_archive_sha256": pin["checksum"], "file_differences": len(differences)}))


def main():
    result = subprocess.run(
        ["cargo", "metadata", "--locked", "--offline", "--format-version", "1",
         "--filter-platform", "aarch64-linux-android"],
        cwd="remote_worker_gui/src-tauri", stdout=subprocess.PIPE,
        check=True, timeout=90,
    )
    cargo_home = Path(os.environ.get("CARGO_HOME", Path.home() / ".cargo"))
    metadata = json.loads(result.stdout)
    measurement = measure_crates(metadata, cargo_home)
    for package in measurement["packages"]:
        print(json.dumps({"android_cargo_package": package}, separators=(",", ":")))
    print(json.dumps({"android_cargo_metadata": {k: v for k, v in measurement.items() if k != "packages"}}))
    try:
        report_tauri_sources(metadata, cargo_home, measurement)
    except (OSError, ValueError, tarfile.TarError) as error:
        print(json.dumps({"tauri_archive_unavailable": str(error)}))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError):
        print(json.dumps({"android_cargo_metadata": None, "decision": "BUILD"}))
