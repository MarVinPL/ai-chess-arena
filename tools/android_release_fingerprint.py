"""Canonical, fail-closed evidence for Android release build inputs.

This is an input fingerprint, not an authorization or proof of a trusted build.
Runtime provenance and APK digests are bound separately by the release lifecycle.
"""
import hashlib
import json
import re
import subprocess
from pathlib import Path

SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"[0-9a-f]{64}")
PACKAGE = "pl.marvin.aichessarena.worker"
TOOLCHAIN = frozenset({"sdk", "ndk", "build_tools", "java", "node", "npm",
                       "rustc", "cargo", "gradle", "tauri", "cmake", "ninja"})
FILE_GROUPS = frozenset({"effective_config", "generated_manifest",
                         "generated_gradle", "dependency_resolution",
                         "workflow", "generator", "native_sources"})


class FingerprintError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise FingerprintError(message)


def canonical_digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=True, allow_nan=False).encode()).hexdigest()


def valid_hex(value, pattern):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def file_digest(path):
    path = Path(path)
    require(path.is_file() and not path.is_symlink(), "missing or unsafe input file")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args])


def source_snapshot(root, expected_sha):
    """Record actual checkout tree and recursively verify initialized gitlinks."""
    root = Path(root)
    require(valid_hex(expected_sha, SHA), "invalid source SHA")
    require(git(root, "rev-parse", "HEAD").decode().strip() == expected_sha,
            "checkout SHA differs")
    require(not git(root, "status", "--porcelain", "--untracked-files=all"),
            "source checkout is dirty")
    tree = git(root, "rev-parse", "HEAD^{tree}").decode().strip()
    require(valid_hex(tree, SHA), "invalid source tree")
    links = {}
    for raw in git(root, "submodule", "status", "--recursive").decode().splitlines():
        require(raw.startswith(" "), "uninitialized or changed gitlink")
        sha, path, *_ = raw[1:].split()
        require(valid_hex(sha, SHA) and path not in links, "invalid gitlink")
        child = root / path
        require(not git(child, "status", "--porcelain", "--untracked-files=all"),
                "dirty submodule")
        links[path] = sha
    return {"sha": expected_sha, "tree": tree, "gitlinks": links}


def build_fingerprint(evidence):
    """Validate a complete evidence record before computing its canonical digest."""
    require(isinstance(evidence, dict) and set(evidence) == {
        "schema", "source", "workflow_sha", "version_code", "version_name",
        "package", "abi", "mode", "toolchain", "files"
    }, "incomplete build evidence")
    require(type(evidence["schema"]) is int and evidence["schema"] == 1, "invalid schema")
    source = evidence["source"]
    require(isinstance(source, dict) and set(source) == {"sha", "tree", "gitlinks"},
            "invalid source evidence")
    require(all(valid_hex(x, SHA) for x in (source["sha"], source["tree"],
                                          evidence["workflow_sha"])), "invalid commit evidence")
    links = source["gitlinks"]
    require(isinstance(links, dict) and all(
        isinstance(k, str) and k and valid_hex(v, SHA) for k, v in links.items()),
        "invalid gitlinks")
    code = evidence["version_code"]
    require(type(code) is int and 0 < code <= 999999999, "invalid versionCode")
    require(isinstance(evidence["version_name"], str) and
            re.fullmatch(r"(?:0|[1-9][0-9]{0,2})(?:\.(?:0|[1-9][0-9]{0,2})){2}",
                         evidence["version_name"]), "invalid versionName")
    require((evidence["package"], evidence["abi"], evidence["mode"]) ==
            (PACKAGE, "arm64-v8a", "release"), "unexpected build identity")
    tools = evidence["toolchain"]
    require(isinstance(tools, dict) and set(tools) == TOOLCHAIN, "incomplete toolchain")
    require(all(isinstance(v, str) and v.strip() and
                v.strip().lower() not in {"unknown", "latest", "stable", "none", "n/a"}
                for v in tools.values()), "unknown toolchain input")
    files = evidence["files"]
    require(isinstance(files, dict) and set(files) == FILE_GROUPS, "incomplete file evidence")
    for group in files.values():
        require(isinstance(group, dict) and bool(group) and all(
            isinstance(k, str) and k and valid_hex(v, DIGEST) for k, v in group.items()),
            "invalid file evidence")
    return canonical_digest(evidence)


def command_version(cwd, *command):
    """Capture the actual installed tool version, never a requested alias."""
    result = subprocess.run(command, cwd=cwd, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, check=True, timeout=60)
    value = result.stdout.strip()
    require(bool(value) and len(value) <= 16384, "missing or excessive tool version")
    return value


def observe_native(sdk):
    if __package__ == "tools":
        from scripts import native_android_toolchain as native
    else:
        import native_android_toolchain as native
    try:
        observed = native.observe(sdk)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        raise FingerprintError("unqualified native toolchain") from exc
    return observed


def collect_toolchain(worker, sdk, *, observed=None):
    worker, sdk = Path(worker), Path(sdk)
    android = worker / "src-tauri/gen/android"
    def properties(relative):
        result = {}
        path = sdk / relative / "source.properties"
        for line in path.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, value = (x.strip() for x in line.split("=", 1))
                require(key not in result, "duplicate SDK metadata")
                result[key] = value
        return result
    expected = {
        "platforms/android-37.2": "2",
        "platforms/android-36": "2",
        "build-tools/37.0.0": "37.0.0",
        "build-tools/36.0.0": "36.0.0",
        "ndk/30.0.16248370": "30.0.16248370",
        "cmdline-tools/24.0": "24.0",
        "platform-tools": "37.0.3",
    }
    installed = {name: properties(name) for name in expected}
    platform = installed["platforms/android-37.2"]
    require(all(installed[name].get("Pkg.Revision") == revision
                for name, revision in expected.items()), "unqualified SDK package revision")
    require(platform.get("AndroidVersion.ApiLevel") == "37.2" and
            platform.get("AndroidVersion.ExtensionLevel") == "24" and
            platform.get("AndroidVersion.PreviewSdkInt") == "0",
            "unqualified Android platform")
    java_version = command_version(worker, "java", "-version")
    lines = java_version.splitlines()
    require(bool(lines) and bool(re.match(r'^openjdk version "27[.]0[.]1[.]1"(?: |$)', lines[0]))
            and any("Temurin-27.0.1.1+4" in line and "(build 27.0.1.1+4)" in line
                    for line in lines[1:]), "unqualified Temurin runtime")
    observed = observe_native(sdk) if observed is None else observed
    return {
        "sdk": platform["Pkg.Revision"],
        "ndk": installed["ndk/30.0.16248370"]["Pkg.Revision"],
        "build_tools": installed["build-tools/37.0.0"]["Pkg.Revision"],
        "java": java_version,
        "node": command_version(worker, "node", "--version"),
        "npm": command_version(worker, "npm", "--version"),
        "rustc": command_version(worker, "rustc", "-vV"),
        "cargo": command_version(worker, "cargo", "--version"),
        "gradle": command_version(android, "./gradlew", "--version"),
        "tauri": command_version(worker, "./node_modules/.bin/tauri", "--version"),
        "cmake": observed["cmake"],
        "ninja": observed["ninja"],
    }


def collect_files(root, paths):
    """Hash explicitly enumerated files with stable relative names."""
    root = Path(root).resolve()
    result = {}
    for item in paths:
        path = Path(item)
        require(not path.is_absolute() and ".." not in path.parts,
                "unsafe evidence path")
        full = root / path
        require(full.resolve().is_relative_to(root), "evidence path escapes root")
        require(not any((root / Path(*path.parts[:i])).is_symlink()
                        for i in range(1, len(path.parts) + 1)), "symlink in evidence path")
        name = path.as_posix()
        require(name not in result, "duplicate evidence path")
        result[name] = file_digest(full)
    require(bool(result), "empty evidence file group")
    return result


def collect_build_inputs(root, *, source, workflow_sha, workflow_file,
                         sdk, native_source, native_sha, dependency_files,
                         version_code, version_name):
    """Collect prepared build inputs; source must be captured before generation.

    dependency_files must name actual resolution evidence produced by the build,
    in addition to the checked-in lockfiles. The trusted workflow file is supplied
    separately because the release workflow and source checkout can differ.
    """
    root = Path(root).resolve()
    worker = root / "remote_worker_gui"
    android = worker / "src-tauri/gen/android"
    require(git(root, "rev-parse", "HEAD").decode().strip() == source["sha"],
            "checkout changed since snapshot")
    require(git(root, "rev-parse", "HEAD^{tree}").decode().strip() == source["tree"],
            "source tree changed since snapshot")
    config_path = worker / "src-tauri/tauri.conf.json"
    config = json.loads(config_path.read_text())
    effective = config["bundle"]["android"]
    require(type(effective.get("versionCode")) is int and
            effective["versionCode"] == version_code and
            effective.get("autoIncrementVersionCode") is False and
            config["version"] == version_name and config["identifier"] == PACKAGE,
            "effective Android configuration differs")
    native = source_snapshot(native_source, native_sha)
    def relative(path):
        return path.relative_to(root)
    def existing_globs(base, patterns):
        return sorted({relative(p) for pattern in patterns for p in base.glob(pattern)
                       if p.is_file()})
    generated_gradle = existing_globs(android, ("*.gradle*", "app/*.gradle*",
                                               "gradle/wrapper/*", "gradle/*.toml",
                                               "gradle.properties", "gradlew", "app/tauri.properties",
                                               "app/*.pro", "buildSrc/*.gradle*", "buildSrc/src/**/*.kt"))
    if __package__ == "tools":
        from scripts import tauri_android_module as isolated
    else:
        import tauri_android_module as isolated
    try:
        module_inputs = isolated.verify(worker, generated=True, allow_build=True)
    except (OSError, ValueError, KeyError) as exc:
        raise FingerprintError("unqualified isolated Tauri Android inputs") from exc
    module_paths = [relative(android / name) for name in module_inputs]
    require(collect_files(root, module_paths) ==
            {relative(android / name).as_posix(): sha for name, sha in module_inputs.items()},
            "isolated module changed during collection")
    generated_gradle = sorted(set(generated_gradle) | set(module_paths))
    require(any(p.name == "gradle-wrapper.properties" for p in generated_gradle),
            "missing Gradle wrapper configuration")
    props = android / "app/tauri.properties"
    actual = {}
    for line in props.read_text().splitlines():
        if line.startswith("tauri.android.version"):
            key, value = line.split("=", 1)
            require(key not in actual, "duplicate generated version property")
            actual[key] = value
    require(actual == {"tauri.android.versionCode": str(version_code),
                       "tauri.android.versionName": version_name},
            "generated Android version differs")
    manifest = relative(android / "app/src/main/AndroidManifest.xml")
    require(bool(dependency_files), "missing resolved dependency evidence")
    groups = {
        "effective_config": collect_files(root, [relative(config_path)]),
        "generated_manifest": collect_files(root, [manifest]),
        "generated_gradle": collect_files(root, generated_gradle),
        "dependency_resolution": collect_files(root, [
            relative(worker / "package-lock.json"), relative(worker / "src-tauri/Cargo.lock"),
            *dependency_files]),
        "workflow": {"trusted-release.yml": file_digest(workflow_file)},
        "generator": collect_files(root, existing_globs(worker, (
            "android/*.py", "android/*.sh", "android/*.kt", "src-tauri/build.rs",
            "src-tauri/icons/*", "package.json", "src-tauri/Cargo.toml"))),
        "native_sources": {"llama-source": canonical_digest(native),
                           **collect_files(root, [relative(worker / "android/arena_llama_bridge.cpp")])},
    }
    require(all(groups["generated_gradle"].get(relative(android / name).as_posix()) == sha
                for name, sha in module_inputs.items()), "isolated module changed during evidence collection")
    observed = observe_native(sdk)
    groups["native_sources"]["native-toolchain-observed-v1"] = canonical_digest(observed)
    evidence = {"schema": 1, "source": source, "workflow_sha": workflow_sha,
                "version_code": version_code, "version_name": version_name,
                "package": PACKAGE, "abi": "arm64-v8a", "mode": "release",
                "toolchain": collect_toolchain(worker, sdk, observed=observed), "files": groups}
    build_fingerprint(evidence)
    return evidence

def verify_build_evidence(path, *, expected, source_sha, source_tree, workflow_sha,
                          workflow_file, version_code, version_name, source_tree_response):
    """Validate untrusted evidence as data against trusted release identity."""
    path = Path(path)
    require(path.is_file() and not path.is_symlink() and 0 < path.stat().st_size <= 1048576,
            "missing or unsafe build evidence")
    def unique_pairs(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, "duplicate evidence key")
            result[key] = value
        return result
    evidence = json.loads(path.read_text(), object_pairs_hook=unique_pairs)
    digest = build_fingerprint(evidence)
    require(valid_hex(expected, DIGEST) and digest == expected, "build fingerprint differs")
    require((evidence["source"]["sha"], evidence["source"]["tree"], evidence["workflow_sha"],
             evidence["version_code"], evidence["version_name"]) ==
            (source_sha, source_tree, workflow_sha, version_code, version_name),
            "build evidence identity differs")
    require(source_tree_response.get("sha") == source_tree and
            source_tree_response.get("truncated") is False and
            isinstance(source_tree_response.get("tree"), list), "incomplete trusted source tree")
    gitlinks = {entry["path"]: entry["sha"] for entry in source_tree_response["tree"]
                if entry.get("mode") == "160000" and entry.get("type") == "commit"}
    require(evidence["source"]["gitlinks"] == gitlinks, "source gitlinks differ")
    require(evidence["files"]["workflow"] == {"trusted-release.yml": file_digest(workflow_file)},
            "trusted workflow digest differs")
    return digest

def verify_native_record(path, expected):
    """Additional current-workflow gate, not a rewrite of historical v1."""
    path = Path(path)
    require(path.is_file() and not path.is_symlink() and 0 < path.stat().st_size <= 1048576,
            "missing or unsafe native record")
    def unique_pairs(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, "duplicate native evidence key")
            result[key] = value
        return result
    value = json.loads(path.read_text(), object_pairs_hook=unique_pairs)
    require(build_fingerprint(value) == expected, "native record fingerprint differs")
    tools = value["toolchain"]
    require(tools["ndk"] == "30.0.16248370" and
            tools["cmake"].splitlines()[0] == "cmake version 4.5.2" and
            tools["ninja"] == "1.13.2", "native toolchain record differs")
    require(valid_hex(value["files"]["native_sources"].get("native-toolchain-observed-v1"), DIGEST),
            "missing observed native toolchain digest")


def normalize_gradle_report(report, configuration):
    """Keep the resolved graph, not the volatile Gradle console envelope."""
    require(configuration in {"universalReleaseCompileClasspath", "universalReleaseRuntimeClasspath"},
            "unexpected Gradle configuration")
    lines = report.splitlines()
    headers = [i for i, line in enumerate(lines) if line.startswith(configuration + " - ")]
    require(len(headers) == 1, "missing or ambiguous Gradle configuration")
    require(any(line.startswith("BUILD SUCCESSFUL") for line in lines), "incomplete Gradle report")
    require(not any(re.search(r"FAILED|Could not resolve|No dependencies", line) for line in lines),
            "unresolved Gradle dependencies")
    graph = []
    for line in lines[headers[0] + 1:]:
        if not line.strip():
            break
        require(re.match(r"^(?:[| ]{5})*(?:[+\\]---) ", line) is not None,
                "unexpected Gradle dependency report line")
        graph.append(line.rstrip())
    require(bool(graph), "empty Gradle dependency graph")
    return configuration + "\n" + "\n".join(graph) + "\n"
