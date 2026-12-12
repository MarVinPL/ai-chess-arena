#!/usr/bin/env python3
"""Fingerprint Android dependency declarations and the observed pinned toolchain."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tomllib

if __name__ == "__main__":
    import tauri_android_module as isolated
    import native_android_toolchain as native
else:
    from scripts import tauri_android_module as isolated
    from scripts import native_android_toolchain as native

NODE_VERSION = "v26.15.0"
NPM_VERSION = "12.2.3"
RUST_VERSION = "1.100.1"


def sdk_revisions(sdk, android_platform):
    """Fingerprint installed package metadata; reject a mislabeled SDK."""
    def props(relative):
        result = {}
        for line in (sdk / relative / "source.properties").read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, value = (x.strip() for x in line.split("=", 1))
                if key in result:
                    raise SystemExit("Duplicate Android SDK metadata")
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
    installed = {name: props(name) for name in expected}
    platform = installed["platforms/android-37.2"]
    if (android_platform != "37.2" or
        platform.get("AndroidVersion.ApiLevel") != android_platform or
        platform.get("AndroidVersion.ExtensionLevel") != "24" or
        platform.get("AndroidVersion.PreviewSdkInt") != "0" or
        any(installed[name].get("Pkg.Revision") != revision for name, revision in expected.items())):
        raise SystemExit("Installed Android SDK metadata differs from cache contract")
    return dict(android_platform=android_platform, platform_revision=platform["Pkg.Revision"],
                build_tools=installed["build-tools/37.0.0"]["Pkg.Revision"],
                ndk=installed["ndk/30.0.16248370"]["Pkg.Revision"])


def observe_toolchain(android_platform):
    """Observe the tools actually selected on PATH; refuse drift before restore."""
    if android_platform != "37.2":
        raise ValueError("Unsupported Android platform")
    versions = {}
    for tool, arg in (("node", "--version"), ("npm", "--version"),
                      ("rustc", "--version"), ("cargo", "--version"), ("java", "-version")):
        versions[tool] = subprocess.check_output(
            [tool, arg], stderr=subprocess.STDOUT, text=True, timeout=15
        ).strip()
    if versions["node"] != NODE_VERSION or versions["npm"] != NPM_VERSION:
        raise SystemExit("Node/npm toolchain differs from the cache contract")
    for tool in ("rustc", "cargo"):
        if not versions[tool].startswith(f"{tool} {RUST_VERSION} "):
            raise SystemExit("Rust/Cargo toolchain differs from the cache contract")
    java = versions["java"].splitlines()
    if (not java or not re.match(r'^openjdk version "27[.]0[.]1[.]1"(?: |$)', java[0])
            or not any("Temurin-27.0.1.1+4" in line and "(build 27.0.1.1+4)" in line
                       for line in java[1:])):
        raise SystemExit("JDK differs from the cache contract")
    sdk = Path(os.environ["ANDROID_HOME"])
    revisions = sdk_revisions(sdk, android_platform)
    return dict(versions, **revisions, **native.observe(sdk))


def cache_key(workspace, runner_os, runner_arch, toolchain):
    root = workspace / "remote_worker_gui"
    android = root / "src-tauri/gen/android"
    if not (android / "app/build.gradle.kts").is_file():
        raise SystemExit("Missing generated Android project")

    npm = json.loads((root / "package-lock.json").read_text(encoding="utf-8"))
    cli = npm["packages"]["node_modules/@tauri-apps/cli"]
    if not cli.get("version") or not cli.get("integrity"):
        raise SystemExit("Unpinned Tauri CLI")
    # Include the actual platform-specific CLI package, not the application version.
    npm_inputs = {name: {k: p[k] for k in ("version", "resolved", "integrity") if k in p}
                  for name, p in npm["packages"].items()
                  if name.startswith("node_modules/@tauri-apps/cli")}
    cargo = tomllib.loads((root / "src-tauri/Cargo.lock").read_text(encoding="utf-8"))
    android_crates = {"wry", "tao", "cargo-mobile2", "jni", "jni-sys", "ndk", "ndk-sys"}
    rust_inputs = sorted(
        ({k: p[k] for k in ("name", "version", "source", "checksum") if k in p}
         for p in cargo["package"]
         if p["name"].startswith("tauri") or p["name"] in android_crates),
        key=lambda p: (p["name"], p["version"], p.get("source", "")),
    )
    if not any(p["name"] == "tauri" for p in rust_inputs):
        raise SystemExit("Missing pinned Tauri crate")
    paths = sorted(
        p for p in android.rglob("*") if p.is_file()
        and (p.name.endswith((".gradle", ".gradle.kts", ".toml", ".lockfile"))
             or p.name in {"gradle.properties", "gradle-wrapper.properties",
                           "verification-metadata.xml", "verification-keyring.keys",
                           "verification-keyring.gpg"}
             or ("buildSrc" in p.relative_to(android).parts
                 and p.suffix in {".kt", ".java", ".groovy"}))
        and not any(x in {".gradle", "build", "target"} for x in p.relative_to(android).parts)
    )
    h = hashlib.sha256(b"gradle-modules-v3\0")
    h.update(json.dumps(toolchain, sort_keys=True, separators=(",", ":")).encode() + b"\0")
    h.update(json.dumps([npm_inputs, rust_inputs], sort_keys=True, separators=(",", ":")).encode() + b"\0")
    for p in paths:
        h.update(p.relative_to(root).as_posix().encode() + b"\0" + hashlib.sha256(p.read_bytes()).digest())
    return f"arena-gradle-modules-v3-{runner_os}-{runner_arch}-{h.hexdigest()}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--android-platform", required=True, choices=["37.2"])
    args = parser.parse_args()
    isolated.verify(Path(".") / "remote_worker_gui")
    toolchain = observe_toolchain(args.android_platform)
    key = cache_key(Path("."), os.environ["RUNNER_OS"], os.environ["RUNNER_ARCH"], toolchain)
    print(key)
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
        print(f"key={key}", file=out)


if __name__ == "__main__":
    main()
