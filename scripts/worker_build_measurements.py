"""Measure generated Android inputs on the build runner before compilation."""

import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys


def file_digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def measure_generated_project(root, gradle_key):
    # Accept both canonical key families without rewriting the key or its digest.
    # This measures the requested key, not a restored cache or resolved dependencies.
    if not re.fullmatch(r"arena-gradle-modules-v[23]-[A-Za-z0-9_-]+-[0-9a-f]{64}", gradle_key):
        raise ValueError("Missing or invalid Gradle dependency key")
    manifest = root / "app/src/main/AndroidManifest.xml"
    inventory = []
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError("Generated project contains a symbolic link")
        if path.is_dir():
            continue
        if not path.is_file():
            raise ValueError("Unsupported generated project entry")
        inventory.append((path.relative_to(root).as_posix(), path.stat().st_mode & 0o777, file_digest(path)))
    encoded = json.dumps(inventory, ensure_ascii=True, separators=(",", ":")).encode()
    return {
        "generated_project": hashlib.sha256(encoded).hexdigest(),
        "manifest": file_digest(manifest),
        "gradle_cache_key": hashlib.sha256(gradle_key.encode()).hexdigest(),
    }


def main():
    root = Path("remote_worker_gui/src-tauri/gen/android")
    materials = measure_generated_project(root, sys.argv[1])
    checkout, tree = subprocess.check_output(
        ["git", "rev-parse", "HEAD", "HEAD^{tree}"], text=True
    ).splitlines()
    print(json.dumps({"checkout_sha": checkout, "source_tree": tree, "materials": materials},
                     sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError):
        print(json.dumps({"measurement": "unavailable", "decision": "BUILD"}))
