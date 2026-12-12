"""Bounded local Gradle dependency transfer; no cache service or network."""
import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
import shutil
import stat

BUDGET = 1_000_000_000
ROOTS = ("caches/modules-2", "wrapper/dists")
MODULE_PREFIX = ("caches", "modules-2", "files-2.1")
SHA1_COMPONENT = re.compile(r"[0-9a-f]{1,40}\Z")


def refuse(reason, name):
    # Escape control characters, keep diagnostics relative and bounded.
    raise ValueError(f"{reason}; entry={ascii(name)[:320]}")


def check_artifact_layout(parts, name):
    if len(parts) != 8 or not SHA1_COMPONENT.fullmatch(parts[-2]):
        refuse("unexpected Gradle artifact layout", name)
    # Gradle 9.6.1 emits fixed-width hex. Existing compatible caches also
    # contain legacy canonical hex names with leading zeroes omitted.
    # No partial digest, arbitrary intermediate padding or case folding.
    component = parts[-2]
    if len(component) != 40 and component.startswith("0") and component != "0":
        refuse("noncanonical Gradle SHA-1 directory", name)
    return component


def hash_file(p, st, name, artifact):
    sha256 = hashlib.sha256()
    sha1 = hashlib.sha1() if artifact else None
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            sha256.update(chunk)
            if sha1 is not None:
                sha1.update(chunk)
    after = p.stat()
    if (after.st_ino, after.st_dev, after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (st.st_ino, st.st_dev, st.st_size, st.st_mtime_ns, st.st_ctime_ns):
        refuse("dependency changed during hash", name)
    if sha1 is not None:
        digest = sha1.hexdigest()
        if artifact not in (digest, digest.lstrip("0") or "0"):
            refuse("Gradle artifact digest mismatch", name)
    return sha256.hexdigest()


def inventory(home):
    rows = {}
    total = 0
    if home.is_symlink() or any(p.is_symlink() for p in home.parents):
        raise ValueError("linked Gradle home")
    for scope in ROOTS:
        root = home / scope
        if not root.is_dir() or any(p.is_symlink() for p in (root, *root.parents)):
            raise ValueError("missing or linked dependency scope")
        stack = [root]
        while stack:
            p = stack.pop()
            st = p.lstat()
            name = p.relative_to(home).as_posix()
            if stat.S_ISDIR(st.st_mode):
                stack.extend(p.iterdir())
                continue
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                refuse("nonregular or linked dependency file", name)
            # Transient Gradle locks/cleanup markers are not reusable dependencies.
            if p.name.endswith((".lock", ".lck")) or p.name == "gc.properties":
                continue
            total += st.st_size
            if total > BUDGET or len(rows) >= 100_000:
                refuse(f"dependency snapshot exceeds budget: bytes={total}, limit={BUDGET}", name)
            parts = p.relative_to(home).parts
            artifact = check_artifact_layout(parts, name) if parts[:3] == MODULE_PREFIX else None
            digest = hash_file(p, st, name, artifact)
            rows[name] = {"size": st.st_size, "sha256": digest, "mode": stat.S_IMODE(st.st_mode)}
    if not any(k.startswith("caches/modules-2/files-2.1/") for k in rows):
        raise ValueError("empty module artifacts")
    if not any(k.startswith("wrapper/dists/") and k.endswith(".ok") for k in rows):
        raise ValueError("missing wrapper completion marker")
    return {"bytes": total, "files": rows}


def transfer(cold, warm):
    if cold.resolve() == warm.resolve() or cold.resolve() in warm.resolve().parents or warm.resolve() in cold.resolve().parents:
        raise ValueError("homes must be independent")
    if warm.is_symlink() or not warm.is_dir() or any(warm.iterdir()):
        raise ValueError("warm home must be empty")
    before = inventory(cold)
    if 2 * before["bytes"] > BUDGET:
        raise ValueError(f"two-home copy exceeds combined dependency budget: bytes={2 * before['bytes']}, limit={BUDGET}")
    for name in sorted(before["files"]):
        src, dst = cold / name, warm / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst, follow_symlinks=False)
    if inventory(warm) != before or inventory(cold) != before:
        raise ValueError("dependency transfer integrity mismatch")
    return before


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cold", type=Path)
    parser.add_argument("warm", type=Path)
    parser.add_argument("manifest", type=Path)
    args = parser.parse_args()
    try:
        result = transfer(args.cold, args.warm)
    except ValueError as exc:
        print(f"LOCAL_GRADLE_SNAPSHOT_REFUSED: {exc}", file=sys.stderr)
        return 1
    payload = json.dumps(result, sort_keys=True, separators=(",", ":")).encode()
    with args.manifest.open("xb") as f:
        f.write(payload)
    print(f"LOCAL_GRADLE_SNAPSHOT_OK bytes={result['bytes']} files={len(result['files'])} sha256={hashlib.sha256(payload).hexdigest()}")


if __name__ == "__main__":
    raise SystemExit(main())
