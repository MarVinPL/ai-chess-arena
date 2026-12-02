"""Bounded local Gradle dependency transfer; no cache service or network."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import stat

BUDGET = 1_000_000_000
ROOTS = ("caches/modules-2", "wrapper/dists")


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
                raise ValueError("nonregular or linked dependency file")
            # Transient Gradle locks/cleanup markers are not reusable dependencies.
            if p.name.endswith((".lock", ".lck")) or p.name == "gc.properties":
                continue
            total += st.st_size
            if total > BUDGET or len(rows) >= 100_000:
                raise ValueError("dependency snapshot exceeds budget")
            with p.open("rb") as f:
                digest = hashlib.file_digest(f, "sha256").hexdigest()
            after = p.stat()
            if (after.st_ino, after.st_dev, after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (st.st_ino, st.st_dev, st.st_size, st.st_mtime_ns, st.st_ctime_ns):
                raise ValueError("dependency changed during hash")
            parts = p.relative_to(home).parts
            if parts[:3] == ("caches", "modules-2", "files-2.1"):
                # Gradle content-addressed artifacts must match their SHA-1 directory.
                if len(parts) != 8 or len(p.parent.name) != 40:
                    raise ValueError("unexpected Gradle artifact layout")
                with p.open("rb") as f:
                    if hashlib.file_digest(f, "sha1").hexdigest() != p.parent.name:
                        raise ValueError("Gradle artifact digest mismatch")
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
        raise ValueError("two-home copy exceeds combined dependency budget")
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
    result = transfer(args.cold, args.warm)
    payload = json.dumps(result, sort_keys=True, separators=(",", ":")).encode()
    with args.manifest.open("xb") as f:
        f.write(payload)
    print(f"LOCAL_GRADLE_SNAPSHOT_OK bytes={result['bytes']} files={len(result['files'])} sha256={hashlib.sha256(payload).hexdigest()}")


if __name__ == "__main__":
    main()
