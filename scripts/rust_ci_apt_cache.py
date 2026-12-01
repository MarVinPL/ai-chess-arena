"""Content-addressed archive cache for the disposable Ubuntu Rust CI runner.

APT resolves against freshly authenticated indexes. Every cached/downloaded
archive is checked against indexed SHA256 and size, then staged under root
ownership. No cache of indexes, installed files, or dpkg database.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import subprocess
import tempfile
import threading
import time
from urllib.parse import quote, unquote, urlsplit

import rust_ci_apt as apt

ARCHIVES = Path("/var/cache/apt/arena-rust-ci-528")
MAX_BYTES = 256 * 1024 * 1024
MAX_FILES = 400
SHA = re.compile(r"[0-9a-f]{64}\Z")
DEB = re.compile(r"[A-Za-z0-9.+%:~_-]+\.deb\Z")
PACKAGE = re.compile(r"[a-z0-9][a-z0-9+.-]*\Z")
POOL = re.compile(r"pool/[A-Za-z0-9.+%:~_/-]+\.deb\Z")
slow_mirror = threading.Event()


def parse_uris(output):
    rows = []
    for line in output.splitlines():
        if not line.startswith("'"):
            continue
        fields = shlex.split(line)
        if len(fields) != 4:
            raise RuntimeError("Unexpected APT archive URI record")
        uri, name, size, _ = fields
        if not DEB.fullmatch(name) or not size.isdecimal() or int(size) <= 0:
            raise RuntimeError("Invalid APT archive metadata")
        package = name.split("_", 1)[0]
        if not PACKAGE.fullmatch(package):
            raise RuntimeError("Invalid APT package name")
        rows.append((uri, name, int(size), package))
    if len(rows) > MAX_FILES or sum(r[2] for r in rows) > MAX_BYTES:
        raise RuntimeError("APT archive plan exceeds cache budget")
    if len({r[1] for r in rows}) != len(rows):
        raise RuntimeError("Duplicate APT archive filename")
    return rows


def indexed_records(output):
    result = []
    for paragraph in output.split("\n\n"):
        fields = dict(line.split(": ", 1) for line in paragraph.splitlines()
                      if re.match(r"^[A-Za-z0-9-]+: ", line))
        path, digest, size = (fields.get(k, "") for k in ("Filename", "SHA256", "Size"))
        if (POOL.fullmatch(path) and ".." not in path.split("/")
                and SHA.fullmatch(digest) and size.isdecimal()):
            result.append((path, int(size), digest))
    return result


def make_manifest(rows, records):
    result = []
    for uri, name, size, _ in rows:
        path = unquote(urlsplit(uri).path)
        matches = {(p, digest) for p, n, digest in records
                   if n == size and path.endswith("/" + unquote(p))}
        if len(matches) != 1:
            raise RuntimeError(f"No unique indexed SHA256 for {name}")
        pool, digest = matches.pop()
        result.append(dict(name=name, size=size, sha256=digest, pool=pool, uri=uri))
    return sorted(result, key=lambda x: x["name"])


def identity(manifest):
    return [{k: e[k] for k in ("name", "size", "sha256", "pool")} for e in manifest]


def resolve(targets):
    if not targets:
        return []
    with tempfile.TemporaryDirectory(prefix="arena-apt-empty-") as directory:
        result = apt.run(["apt-get", "-o", "Debug::NoLocking=true",
                          "-o", "Dir::Cache::archives=" + directory,
                          "--print-uris", "--download-only", "-y", "--no-remove",
                          "install", *targets], capture=True)
    rows = parse_uris(result.stdout)
    if not rows:
        raise RuntimeError("Nonempty APT plan returned no archive URIs")
    records = apt.run(["apt-cache", "show", *sorted({r[3] for r in rows})], capture=True)
    return make_manifest(rows, indexed_records(records.stdout))


def checked_bytes(path, entry):
    try:
        # Open with O_NOFOLLOW; never hash special files or unbounded inputs.
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size != entry["size"]:
                return False
            return hashlib.file_digest(stream, "sha256").hexdigest() == entry["sha256"]
    except OSError:
        return False


def official_host(url):
    p = urlsplit(url)
    host = p.hostname or ""
    return (p.scheme in ("http", "https") and not p.username and not p.password
            and not p.query and not p.fragment
            and (host in ("archive.ubuntu.com", "security.ubuntu.com")
                 or host.endswith(".archive.ubuntu.com")))


def urls(entry):
    source = urlsplit(entry["uri"])
    suffix = "/" + unquote(entry["pool"])
    primary = []
    pool = quote(unquote(entry["pool"]), safe="/+.:~-_")
    if not slow_mirror.is_set():
        if official_host(entry["uri"]) and unquote(source.path).endswith(suffix):
            primary.append(entry["uri"])
        elif (source.scheme == "mirror+file"
              and unquote(source.path) == "/etc/apt/apt-mirrors.txt" + suffix):
            # Ubuntu runner mirror list only. Ignore unrelated/third-party URLs.
            mirror_file = Path("/etc/apt/apt-mirrors.txt")
            if mirror_file.is_file():
                for line in mirror_file.read_text().splitlines():
                    fields = line.split()
                    if fields and official_host(fields[0]):
                        primary.append(fields[0].rstrip("/") + "/" + pool)
                        break
    official = ["https://archive.ubuntu.com/ubuntu/" + pool,
                "https://security.ubuntu.com/ubuntu/" + pool]
    return list(dict.fromkeys(primary + official))


def obtain(entry, cache):
    path = cache / (entry["sha256"] + ".deb")
    if checked_bytes(path, entry):
        return True
    if path.is_symlink() or path.exists():
        if path.is_dir() and not path.is_symlink():
            raise RuntimeError("Unexpected directory in archive cache")
        path.unlink()
    with tempfile.TemporaryDirectory(dir=cache, prefix="download-") as tmp:
        target = Path(tmp) / "archive.deb"
        for url in urls(entry):
            try:
                apt.run(["curl", "--fail", "--silent", "--show-error",
                         "--location", "--proto", "=http,https",
                         "--proto-redir", "=http,https", "--connect-timeout", "8",
                         "--max-time", "25", "--max-filesize", str(entry["size"]),
                         "--output", str(target), url])
                if checked_bytes(target, entry):
                    target.replace(path)
                    return False
                print(f"Rejected archive {entry['name']}: size or SHA256 mismatch", flush=True)
            except subprocess.CalledProcessError:
                print(f"Download failed: {entry['name']} from {urlsplit(url).hostname}", flush=True)
            slow_mirror.set()
            target.unlink(missing_ok=True)
    raise RuntimeError(f"No verified archive obtained: {entry['name']}")


def prepare(cache, manifest):
    if cache.is_symlink() or (cache.exists() and not cache.is_dir()):
        raise RuntimeError("Invalid archive cache directory")
    cache.mkdir(parents=True, exist_ok=True)
    expected = {e["sha256"] + ".deb" for e in manifest}
    for path in cache.iterdir():
        if path.name not in expected:
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            else:
                path.unlink()
    unique = {e["sha256"]: e for e in manifest}
    with ThreadPoolExecutor(max_workers=6) as pool:
        hits = list(pool.map(lambda e: obtain(e, cache), unique.values()))
    print(f"APT_CACHE hit={sum(hits)} downloaded={len(hits)-sum(hits)} "
          f"bytes={sum(e['size'] for e in unique.values())}", flush=True)


def stage(cache, manifest):
    # Fresh root-owned directory, never pass user-writable archives to dpkg.
    apt.run(["sudo", "-n", "mkdir", "-m", "0755", str(ARCHIVES)])
    apt.run(["sudo", "-n", "mkdir", "-m", "0755", str(ARCHIVES / "partial")])
    for entry in manifest:
        source = cache / (entry["sha256"] + ".deb")
        if not checked_bytes(source, entry):
            raise RuntimeError("Archive changed before staging")
        target = ARCHIVES / entry["name"]
        apt.run(["sudo", "-n", "install", "-m", "0644", str(source), str(target)])
        if not checked_bytes(target, entry):
            raise RuntimeError("Staged archive failed SHA256 verification")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("phase", choices=("manifest", "download", "install"))
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    args = parser.parse_args()
    start = time.monotonic()
    try:
        targets = apt.require_plan(args.plan)
        manifest = resolve(targets)
        if args.phase == "manifest":
            args.manifest.write_text(json.dumps(identity(manifest), sort_keys=True) + "\n")
            digest = hashlib.sha256(json.dumps(identity(manifest), sort_keys=True).encode()).hexdigest()
            with open(os.environ["GITHUB_OUTPUT"], "a") as out:
                print(f"digest={digest}", file=out)
                print(f"needed={'true' if targets else 'false'}", file=out)
            return
        if identity(manifest) != json.loads(args.manifest.read_text()):
            raise RuntimeError("APT archive manifest changed since planning")
        if not targets:
            print("No changes needed")
            return
        if args.phase == "download":
            prepare(args.cache, manifest)
        else:
            stage(args.cache, manifest)
            apt.apt(240, "-o", "Dir::Cache::archives=" + str(ARCHIVES),
                    "-y", "--no-remove", "--no-download", "install", *targets)
    finally:
        print(f"APT_CACHE_PHASE {args.phase} seconds={time.monotonic()-start:.3f}", flush=True)


if __name__ == "__main__":
    main()
