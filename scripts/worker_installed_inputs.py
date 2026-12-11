"""Read-only inventory of installed Android build inputs on the CI runner."""

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys


def tree_digest(root, *, external_files=frozenset(), diagnostic_output_paths=frozenset()):
    """Hash entries and in-tree link targets using installation-relative names."""
    root = root.resolve(strict=True)
    if not root.is_dir():
        raise ValueError("Expected an installation directory")
    digest = hashlib.sha256(b"arena-installed-tree-v1\0")
    count = 0
    def fail_walk(error):
        raise error

    paths = []
    for directory, directories, files in os.walk(root, onerror=fail_walk):
        paths.extend(Path(directory) / name for name in directories + files)
    for path in sorted(paths):
        mode = path.lstat().st_mode
        if stat.S_ISLNK(mode):
            target = path.resolve(strict=True)
            if target.is_relative_to(root):
                content = target.relative_to(root).as_posix()
            elif target in external_files and target.is_file():
                with target.open("rb") as stream:
                    content = [str(target), target.stat().st_mode, hashlib.file_digest(stream, "sha256").hexdigest()]
                count += 1
            else:
                raise ValueError(f"Unmeasured link {path.relative_to(root)} -> {target}")
        elif stat.S_ISREG(mode):
            with path.open("rb") as stream:
                content = hashlib.file_digest(stream, "sha256").hexdigest()
            if path.relative_to(root).as_posix() in diagnostic_output_paths:
                content = "generated-output-content"
            count += 1
        elif stat.S_ISDIR(mode):
            content = ""
        else:
            raise ValueError("Unsupported installation entry")
        record = [path.relative_to(root).as_posix(), mode, content]
        digest.update(json.dumps(record, separators=(",", ":")).encode() + b"\n")
    if not count:
        raise ValueError("Empty installation")
    return digest.hexdigest()


def installed_inputs(project):
    sdk = Path(os.environ["ANDROID_HOME"])
    roots = {
        "android_build_tools": sdk / "build-tools/36.0.0",
        "android_cmdline_tools": sdk / "cmdline-tools/22.0",
        "android_platform": sdk / "platforms/android-37.0",
        "android_platform_tools": sdk / "platform-tools",
        "ndk": Path(os.environ["NDK_HOME"]),
        "jdk": Path(os.environ["JAVA_HOME"]),
        "npm_dependencies": project.absolute() / "node_modules",
    }
    node = shutil.which("node")
    tool_cache = os.environ.get("RUNNER_TOOL_CACHE")
    if node and tool_cache:
        prefix = Path(node).resolve().parent.parent
        if prefix.is_relative_to(Path(tool_cache).resolve() / "node"):
            roots["node_distribution"] = prefix
    rust = subprocess.run(["rustc", "--print", "sysroot"], capture_output=True,
                          text=True, check=True, timeout=15).stdout.strip()
    if rust and Path(rust).is_absolute():
        roots["rust_toolchain"] = Path(rust)
    wrapper = project / "src-tauri/gen/android/gradle/wrapper/gradle-wrapper.properties"
    if wrapper.is_file():
        match = re.search(r"/(gradle-([\d.]+)-(?:bin|all))\.zip\s*$", wrapper.read_text(), re.M)
        if match:
            cache = Path(os.environ.get("GRADLE_USER_HOME", Path.home() / ".gradle"))
            candidates = list((cache / "wrapper/dists" / match[1]).glob("*/gradle-" + match[2]))
            if len(candidates) == 1:
                roots["gradle_distribution"] = candidates[0]
    measured = {}
    for key, root in roots.items():
        try:
            if not root.is_absolute() or root == Path("/"):
                raise ValueError("Missing installation root")
            external = {Path("/etc/ssl/certs/adoptium/cacerts")} if key == "jdk" else set()
            measured[key] = tree_digest(root, external_files=external)
        except (OSError, ValueError, RuntimeError) as error:
            print(f"Unavailable installed input {key}: {error}", file=sys.stderr)
            measured[key] = None
    return measured
