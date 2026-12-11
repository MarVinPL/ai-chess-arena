"""Measure external crates in the locked, offline Android Cargo metadata graph."""

import hashlib
import json
import os
from pathlib import Path
import subprocess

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


def main():
    result = subprocess.run(
        ["cargo", "metadata", "--locked", "--offline", "--format-version", "1",
         "--filter-platform", "aarch64-linux-android"],
        cwd="remote_worker_gui/src-tauri", stdout=subprocess.PIPE,
        check=True, timeout=90,
    )
    cargo_home = Path(os.environ.get("CARGO_HOME", Path.home() / ".cargo"))
    measurement = measure_crates(json.loads(result.stdout), cargo_home)
    for package in measurement.pop("packages"):
        print(json.dumps({"android_cargo_package": package}, separators=(",", ":")))
    print(json.dumps({"android_cargo_metadata": measurement}))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError):
        print(json.dumps({"android_cargo_metadata": None, "decision": "BUILD"}))
