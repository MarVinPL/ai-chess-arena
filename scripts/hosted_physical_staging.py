"""PhysicalStagingQualificationV1 / #631 (EPIC #505 E).

Physical qualification of pinned Android SDK/NDK staging on one GitHub-hosted
image. Bounds are enforced by the filesystem, not by accounting:

A  staging pool bytes    fixed-size, fully preallocated ext4 image (BYTE_CAP)
E  out-of-pool bytes     second fixed-size ext4 image for evidence/reports
J  staging pool inodes   mkfs -N on the pool (ENTRY_CAP)
K  out-of-pool inodes    mkfs -N on the evidence image (+2 image files on host)

Admission before any allocation: F >= max(BOOTSTRAP, RESERVE + A + E) bytes and
free inodes > K on the host device of RUNNER_TEMP. Every write path is checked
to live on the expected mounted device. ENOSPC, unknown capacity, mount/device
drift, identity mismatch or interruption fail closed. Cleanup removes only the
two image files created by this run, after unmount.

The result is evidence only. QUALIFIED_PROFILES in hosted_disk_admission.py
stays empty; a profile needs separate acceptance by the owner.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import time
import urllib.request
import zipfile

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import static_staging_controller as ctl  # noqa: E402

CONTRACT = "PhysicalStagingQualificationV1"
POOL_BYTES = ctl.BYTE_CAP            # A
POOL_INODES = ctl.ENTRY_CAP          # J (requested; ext4 may round up per group)
EVIDENCE_BYTES = 64 * 1024 * 1024    # E
EVIDENCE_INODES = 256                # K (+ 2 host image files)
HOST_INODES = EVIDENCE_INODES + 2
PROBE_BYTES = 32 * 1024 * 1024       # tiny pool for exhaustion probes (inside E budget check)
PROBE_INODES = 128
BLOCK = 4096
# Bytes other processes (runner logs, diagnostics) may write on the host while we
# run. Observation only, recorded, never credited.
OUTSIDE_TOLERANCE = 512 * 1024 * 1024
DOWNLOAD_TIMEOUT = 120
PART = 8000
REPOSITORY = "MarVinPL/ai-chess-arena"


def require(ok, message):
    if not ok:
        raise ctl.Refused(message)


# ---------------------------------------------------------------- context
def verify_context(env, sha, machine):
    for key, value in {
        "GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted",
        "RUNNER_OS": "Linux", "RUNNER_ARCH": "X64", "ImageOS": "ubuntu24",
        "GITHUB_REPOSITORY": REPOSITORY,
    }.items():
        require(env.get(key) == value, "unqualified " + key)
    require(env.get("GITHUB_EVENT_NAME") in ("pull_request", "workflow_dispatch"),
            "unqualified event")
    require(machine == "x86_64", "wrong architecture")
    require(re.fullmatch(r"[0-9a-f]{40}", sha or "") is not None, "checkout SHA")
    for key in ("GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT"):
        require(re.fullmatch(r"[1-9][0-9]*", env.get(key, "")) is not None, "missing " + key)
    require(re.fullmatch(r"[A-Za-z0-9._-]{1,100}", env.get("ImageVersion", "")) is not None,
            "missing runner image version")
    return {"repository": env["GITHUB_REPOSITORY"], "event": env["GITHUB_EVENT_NAME"],
            "sha": sha, "workflow_ref": env.get("GITHUB_WORKFLOW_REF", ""),
            "workflow_sha": env.get("GITHUB_WORKFLOW_SHA", ""),
            "run_id": env["GITHUB_RUN_ID"], "attempt": env["GITHUB_RUN_ATTEMPT"],
            "job": env.get("GITHUB_JOB", ""), "image_os": env["ImageOS"],
            "image_version": env["ImageVersion"], "runner_name": env.get("RUNNER_NAME", "")}


# ---------------------------------------------------------------- mounts
def unescape(value):
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), value)


def parse_mountinfo(text):
    rows = []
    for line in text.splitlines():
        fields = line.split()
        require(len(fields) >= 10 and "-" in fields, "unknown mountinfo")
        sep = fields.index("-")
        rows.append({"mount_id": fields[0], "dev": fields[2], "root": unescape(fields[3]),
                     "point": unescape(fields[4]), "options": fields[5],
                     "fstype": fields[sep + 1], "source": unescape(fields[sep + 2])})
    require(bool(rows), "missing mount identity")
    return rows


def mount_of(path, rows):
    p = Path(path)
    candidates = [r for r in rows if p == Path(r["point"]) or Path(r["point"]) in p.parents]
    require(bool(candidates), "missing mountpoint")
    return max(candidates, key=lambda r: len(Path(r["point"]).parts))


def read_mounts():
    with open("/proc/self/mountinfo", encoding="utf-8") as stream:
        return parse_mountinfo(stream.read())


def observe(path):
    p = Path(path)
    require(p.is_absolute() and p == p.resolve(strict=True) and p.is_dir(),
            "noncanonical or missing directory")
    st = p.stat()
    v = os.statvfs(p)
    require(v.f_frsize > 0 and v.f_blocks > 0 and v.f_files > 0, "unknown filesystem capacity")
    m = mount_of(p, read_mounts())
    dev = f"{os.major(st.st_dev)}:{os.minor(st.st_dev)}"
    require(m["dev"] == dev, "mount/device mismatch")
    return {"path": str(p), "dev": dev, "fstype": m["fstype"], "source": m["source"],
            "mountpoint": m["point"], "mount_root": m["root"], "mount_id": m["mount_id"],
            "block": v.f_frsize, "total_bytes": v.f_blocks * v.f_frsize,
            "free_bytes": v.f_bavail * v.f_frsize,
            "used_bytes": (v.f_blocks - v.f_bfree) * v.f_frsize,
            "total_inodes": v.f_files, "free_inodes": v.f_favail,
            "used_inodes": v.f_files - v.f_ffree}


def host_rows(env):
    roles = {"workspace": "GITHUB_WORKSPACE", "temp": "RUNNER_TEMP", "home": "HOME",
             "toolcache": "RUNNER_TOOL_CACHE", "sdk": "ANDROID_HOME"}
    out = {}
    for role, key in roles.items():
        try:
            out[role] = observe(env[key])
        except (KeyError, OSError, ctl.Refused) as exc:
            out[role] = {"unavailable": str(exc)}
    for extra in ("/", "/mnt"):
        try:
            out["mount:" + extra] = observe(extra)
        except (OSError, ctl.Refused) as exc:
            out["mount:" + extra] = {"unavailable": str(exc)}
    return out


# ---------------------------------------------------------------- admission
def admit_host(free_bytes, free_inodes):
    """Admission on the host device before allocation; nothing is credited."""
    need = max(ctl.BOOTSTRAP, ctl.RESERVE + POOL_BYTES + EVIDENCE_BYTES + PROBE_BYTES)
    require(type(free_bytes) is int and type(free_inodes) is int, "unknown host capacity")
    require(free_bytes >= need, f"CAPACITY_HOLD: free {free_bytes} < required {need}")
    require(free_inodes > HOST_INODES, "CAPACITY_HOLD: insufficient host inodes")
    return {"required_bytes": need, "required_inodes": HOST_INODES + 1,
            "free_bytes": free_bytes, "free_inodes": free_inodes}


# ---------------------------------------------------------------- loop pools
def run(cmd, timeout=300):
    return subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=timeout)


class Pool:
    """Fixed-size preallocated ext4 image mounted via loop; enforces bytes/inodes."""

    def __init__(self, image, mountpoint, size, inodes):
        self.image, self.mountpoint, self.size, self.inodes = Path(image), Path(mountpoint), size, inodes
        self.dev = None
        self.created = False
        self.mounted = False

    def create(self):
        require(not self.image.exists() and not self.mountpoint.exists(), "pool path exists")
        fd = os.open(self.image, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        self.created = True
        try:
            os.posix_fallocate(fd, 0, self.size)
        finally:
            os.close(fd)
        st = os.stat(self.image, follow_symlinks=False)
        require(stat.S_ISREG(st.st_mode) and st.st_size == self.size
                and st.st_blocks * 512 >= self.size, "image not fully preallocated")
        run(["mkfs.ext4", "-q", "-F", "-m", "0", "-b", str(BLOCK), "-N", str(self.inodes),
             "-E", "lazy_itable_init=0,lazy_journal_init=0,nodiscard", str(self.image)])
        self.mountpoint.mkdir(mode=0o700)
        run(["sudo", "-n", "mount", "-t", "ext4", "-o", "loop,nosuid,nodev,noexec",
             str(self.image), str(self.mountpoint)])
        self.mounted = True
        run(["sudo", "-n", "chown", f"{os.getuid()}:{os.getgid()}", str(self.mountpoint)])
        self.dev = self.check()["dev"]
        return self.check()

    def check(self):
        row = observe(self.mountpoint)
        require(row["mountpoint"] == str(self.mountpoint) and row["fstype"] == "ext4"
                and row["source"].startswith("/dev/loop"), "pool mount drift")
        require(self.dev is None or row["dev"] == self.dev, "pool device drift")
        require(row["total_bytes"] <= self.size, "pool larger than image")
        return row

    def inside(self, path):
        p = Path(path)
        require(p == self.mountpoint or self.mountpoint in p.parents, "path outside pool")
        parent = p if p.is_dir() and not p.is_symlink() else p.parent
        cur = self.mountpoint
        for part in parent.relative_to(self.mountpoint).parts:
            cur = cur / part
            require(not cur.is_symlink(), "symlink in staging parent")
        while not parent.exists():
            parent = parent.parent
        st = os.stat(parent, follow_symlinks=False)
        require(stat.S_ISDIR(st.st_mode) and
                f"{os.major(st.st_dev)}:{os.minor(st.st_dev)}" == self.dev, "write off pool device")
        return p

    def destroy(self):
        """Remove only this run's image after unmount; never touches other paths."""
        errors = []
        if self.mounted:
            try:
                run(["sudo", "-n", "umount", str(self.mountpoint)])
                self.mounted = False
            except subprocess.SubprocessError as exc:
                errors.append("umount: " + str(exc))
        if not self.mounted:
            try:
                if self.mountpoint.is_dir() and not self.mountpoint.is_symlink():
                    self.mountpoint.rmdir()
            except OSError as exc:
                errors.append("rmdir: " + str(exc))
            if self.created and self.image.is_file() and not self.image.is_symlink():
                loops = run(["losetup", "-j", str(self.image)]).stdout.strip()
                if loops:
                    errors.append("loop still attached")
                else:
                    self.image.unlink()
                    self.created = False
        return errors


# ---------------------------------------------------------------- staging
def entry_name(name):
    name = name[:-1] if name.endswith("/") else name
    if name.startswith("./"):
        name = name[2:]
    return name


def safe_link(rel, target):
    require(isinstance(target, str) and target and not target.startswith("/")
            and "\\" not in target and "\0" not in target, "unsafe link target")
    depth = len(rel.split("/")) - 1
    for part in target.split("/"):
        if part == "..":
            depth -= 1
            require(depth >= 0, "escaping link")
        elif part not in ("", "."):
            depth += 1


def extract_zip(archive, dest, guard):
    with zipfile.ZipFile(archive) as zf:
        for info in zf.infolist():
            name = entry_name(info.filename)
            if not name:
                continue
            ctl.path_parts(name)
            mode = (info.external_attr >> 16) & 0o177777
            out = dest / name
            guard(out)
            if info.is_dir() or stat.S_ISDIR(mode):
                out.mkdir(parents=True, exist_ok=True)
                continue
            out.parent.mkdir(parents=True, exist_ok=True)
            if stat.S_ISLNK(mode):
                target = zf.read(info).decode("utf-8")
                safe_link(name, target)
                os.symlink(target, out)
                continue
            perm = (mode & 0o755) if mode & 0o777 else 0o644
            fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, perm)
            with os.fdopen(fd, "wb") as sink, zf.open(info) as src:
                shutil.copyfileobj(src, sink, 1024 * 1024)


def extract_tar(archive, dest, guard):
    with tarfile.open(archive) as tf:
        for member in tf:
            name = entry_name(member.name)
            if not name:
                continue
            ctl.path_parts(name)
            require(member.isdir() or member.isfile() or member.issym() or member.islnk(),
                    "unsupported tar member")
            guard(dest / name)
            tf.extract(member, dest, filter="data")


def tree_counts(root, explicit_root):
    counts = {"dir": 1 if explicit_root else 0, "file": 0, "symlink": 0}
    logical = alloc = 0
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            st = os.lstat(os.path.join(dirpath, name))
            if stat.S_ISLNK(st.st_mode):
                counts["symlink"] += 1
            elif stat.S_ISDIR(st.st_mode):
                counts["dir"] += 1
            elif stat.S_ISREG(st.st_mode):
                counts["file"] += 1
                logical += st.st_size
                alloc += st.st_blocks * 512
            else:
                raise ctl.Refused("unexpected entry type")
    return counts, logical, alloc


def compare_tree(pin, counts, logical):
    want = dict(pin.counts)
    match = (all(counts.get(k, 0) == want.get(k, 0) for k in set(counts) | set(want))
             and sum(counts.values()) == pin.entries)
    return {"counts_match": match,
            "logical_match": logical == pin.logical_bytes,
            "expected_counts": want, "observed_counts": counts,
            "expected_logical": pin.logical_bytes, "observed_logical": logical}


def download(pin, path, guard):
    guard(path.parent)
    h = hashlib.sha256()
    req = urllib.request.Request(pin.url, headers={"User-Agent": "ai-chess-arena-staging/1"})
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as sink, urllib.request.urlopen(req, timeout=DOWNLOAD_TIMEOUT) as resp:
        remaining = pin.archive_bytes
        while True:
            chunk = resp.read(min(1024 * 1024, remaining + 1))
            if not chunk:
                break
            require(len(chunk) <= remaining, "archive larger than pin")
            remaining -= len(chunk)
            h.update(chunk)
            sink.write(chunk)
        require(remaining == 0, "archive shorter than pin")
    with open(path, "rb") as stream:
        ctl.verify_archive(pin, stream)
    return h.hexdigest()


def stage_all(pool, temp_row_path, log):
    """Download, verify and extract all 16 pins in controller order."""
    pins = ctl.pins()
    root = pool.mountpoint
    (root / "archives").mkdir()
    (root / "tree").mkdir()
    peak = {"pool_used_bytes": 0, "pool_used_inodes": 0}
    items = []

    def sample(tag):
        row = pool.check()
        host = observe(temp_row_path)
        peak["pool_used_bytes"] = max(peak["pool_used_bytes"], row["used_bytes"])
        peak["pool_used_inodes"] = max(peak["pool_used_inodes"], row["used_inodes"])
        log({"sample": tag, "pool_used_bytes": row["used_bytes"],
             "pool_used_inodes": row["used_inodes"], "pool_free_bytes": row["free_bytes"],
             "host_free_bytes": host["free_bytes"], "host_free_inodes": host["free_inodes"]})
        return row, host

    sample("start")
    for index, pin in enumerate(pins):
        started = time.monotonic()
        archive = root / "archives" / f"{index:02d}.bin"
        dest = root / "tree" / f"{index:02d}"
        dest.mkdir()
        sha = download(pin, archive, pool.inside)
        sample(f"{index:02d}:downloaded")
        if pin.url.endswith(".zip"):
            extract_zip(archive, dest, pool.inside)
        else:
            extract_tar(archive, dest, pool.inside)
        sample(f"{index:02d}:extracted")
        archive.unlink()
        # hs-tree "." is the archive's single top directory, already on disk.
        counts, logical, alloc = tree_counts(dest, False)
        row, _ = sample(f"{index:02d}:released")
        result = {"index": index, "item": pin.item, "archive_sha256": sha,
                  "archive_bytes": pin.archive_bytes, "allocated_bytes": alloc,
                  "seconds": round(time.monotonic() - started, 1)}
        result.update(compare_tree(pin, counts, logical))
        items.append(result)
        log({"item": result})
    final, host = sample("final")
    return {"items": items, "peak": peak, "retained_pool_used_bytes": final["used_bytes"],
            "retained_pool_used_inodes": final["used_inodes"]}


# ---------------------------------------------------------------- fail-closed probes
def probe_exhaustion(pool, host_path):
    """Physical ENOSPC on a tiny pool; host free bytes must not move."""
    before = observe(host_path)["free_bytes"]
    out = {}
    blob = b"\0" * (1024 * 1024)
    path = pool.inside(pool.mountpoint / "fill")
    try:
        with open(path, "wb") as sink:
            while True:
                sink.write(blob)
                sink.flush()
                os.fsync(sink.fileno())
    except OSError as exc:
        out["bytes"] = {"errno": exc.errno, "enospc": exc.errno == 28}
    path.unlink()
    created = 0
    try:
        d = pool.inside(pool.mountpoint)
        while True:
            os.close(os.open(d / f"i{created}", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
            created += 1
            require(created < 100_000, "inode limit not enforced")
    except OSError as exc:
        out["inodes"] = {"errno": exc.errno, "enospc": exc.errno == 28, "created": created}
    for i in range(created):
        os.unlink(pool.mountpoint / f"i{i}")
    # Interrupted write: child killed mid-stream leaves a partial file that we
    # identify by exact name and remove; nothing else is deleted.
    partial = pool.inside(pool.mountpoint / "partial")
    child = subprocess.Popen([sys.executable, "-I", "-c",
                              "import sys,time\nf=open(sys.argv[1],'wb')\n"
                              "while True:\n f.write(b'x'*65536); f.flush(); time.sleep(0.01)",
                              str(partial)])
    deadline = time.monotonic() + 10
    while (not partial.exists() or partial.stat().st_size < 65536) and time.monotonic() < deadline:
        time.sleep(0.05)
    child.send_signal(signal.SIGKILL)
    child.wait(timeout=10)
    size = partial.stat().st_size if partial.exists() else -1
    if partial.exists():
        partial.unlink()
    out["interrupted"] = {"partial_bytes": size, "removed": not partial.exists(),
                          "killed": child.returncode == -signal.SIGKILL}
    # Off-pool write must be refused by the guard.
    try:
        pool.inside(Path(host_path) / "outside")
        out["off_pool_refused"] = False
    except ctl.Refused:
        out["off_pool_refused"] = True
    leftovers = sorted(p.name for p in pool.mountpoint.iterdir() if p.name != "lost+found")
    after = observe(host_path)["free_bytes"]
    out["host_free_delta"] = after - before
    out["leftovers"] = leftovers
    out["pass"] = (out.get("bytes", {}).get("enospc") is True
                   and out.get("inodes", {}).get("enospc") is True
                   and out["interrupted"]["removed"] and out["interrupted"]["killed"]
                   and out["interrupted"]["partial_bytes"] > 0
                   and out["off_pool_refused"] and not leftovers
                   and abs(out["host_free_delta"]) <= OUTSIDE_TOLERANCE)
    return out


# ---------------------------------------------------------------- verdict/report
def verdict(report):
    reasons = []
    if not report.get("admission", {}).get("admitted"):
        reasons.append("admission")
    pool = report.get("pool", {})
    if not (pool.get("total_bytes", POOL_BYTES + 1) <= POOL_BYTES
            and pool.get("total_inodes", 0) >= POOL_INODES):
        reasons.append("pool bounds")
    staging = report.get("staging", {})
    items = staging.get("items", [])
    if len(items) != 16:
        reasons.append("incomplete staging")
    if any(not (i.get("counts_match") and i.get("logical_match")) for i in items):
        reasons.append("tree identity mismatch")
    if not report.get("probes", {}).get("pass"):
        reasons.append("fail-closed probes")
    cleanup = report.get("cleanup", {})
    if cleanup.get("errors") or not cleanup.get("host_restored"):
        reasons.append("cleanup")
    if report.get("error"):
        reasons.append("error: " + report["error"])
    return ("PHYSICAL_EVIDENCE_PASS" if not reasons else "NO-GO"), reasons


def canonical(report):
    body = {k: v for k, v in report.items() if k != "report_sha256"}
    raw = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return raw, hashlib.sha256(raw.encode("ascii")).hexdigest()


def report_lines(report):
    raw, digest = canonical(report)
    parts = [raw[i:i + PART] for i in range(0, len(raw), PART)] or [""]
    yield f"STAGING_QUALIFICATION_BEGIN {CONTRACT} parts={len(parts)} sha256={digest}"
    for n, part in enumerate(parts, 1):
        yield f"STAGING_QUALIFICATION_PART {n:03d} {part}"
    yield f"STAGING_QUALIFICATION_END sha256={digest}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence-dir", type=Path, required=True,
                        help="output directory (copied out of the evidence pool at the end)")
    args = parser.parse_args()
    env = os.environ
    sha = run(["git", "-C", env["GITHUB_WORKSPACE"], "rev-parse", "HEAD"], 10).stdout.strip()
    report = {"contract": CONTRACT, "issue": 631, "result": "NO-GO",
              "qualified_profiles": {}, "reclaim_credit": 0,
              "bounds": {"A_pool_bytes": POOL_BYTES, "E_evidence_bytes": EVIDENCE_BYTES,
                         "J_pool_inodes": POOL_INODES, "K_outside_inodes": HOST_INODES,
                         "probe_bytes": PROBE_BYTES, "reserve": ctl.RESERVE,
                         "bootstrap": ctl.BOOTSTRAP,
                         "rule": "F >= max(16000000000, 10000000000 + A + E)"}}
    temp = Path(env.get("RUNNER_TEMP", "/nonexistent")).resolve()
    base = temp / f"arena-staging-{env.get('GITHUB_RUN_ID', '0')}-{env.get('GITHUB_RUN_ATTEMPT', '0')}"
    pools = []
    events = []
    try:
        report["context"] = verify_context(env, sha, platform.machine())
        report["host_before"] = host_rows(env)
        report["mounts"] = [{k: r[k] for k in ("point", "fstype", "source", "dev", "root")}
                            for r in read_mounts()]
        temp_row = observe(temp)
        report["admission"] = admit_host(temp_row["free_bytes"], temp_row["free_inodes"])
        report["admission"]["admitted"] = True
        base.mkdir(mode=0o700)
        evidence = Pool(base / "evidence.img", base / "evidence", EVIDENCE_BYTES, EVIDENCE_INODES)
        pools.append(evidence)
        report["evidence_pool"] = evidence.create()
        log_path = evidence.inside(evidence.mountpoint / "events.jsonl")
        log_stream = open(log_path, "a", encoding="utf-8")

        def log(row):
            events.append(row)
            log_stream.write(json.dumps(row, sort_keys=True) + "\n")
            log_stream.flush()
            print("STAGING_EVENT", json.dumps(row, sort_keys=True), flush=True)

        probe = Pool(base / "probe.img", base / "probe", PROBE_BYTES, PROBE_INODES)
        pools.append(probe)
        probe.create()
        report["probes"] = probe_exhaustion(probe, temp)
        report["probe_cleanup_errors"] = probe.destroy()
        pool = Pool(base / "pool.img", base / "pool", POOL_BYTES, POOL_INODES)
        pools.append(pool)
        report["pool"] = pool.create()
        report["staging"] = stage_all(pool, temp, log)
        report["pool_final"] = pool.check()
        log_stream.close()
    except (ctl.Refused, OSError, ValueError, KeyError, subprocess.SubprocessError,
            zipfile.BadZipFile, tarfile.TarError) as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        args.evidence_dir.mkdir(parents=True, exist_ok=True)
        for p in pools:
            if p.mounted and (p.mountpoint / "events.jsonl").is_file():
                shutil.copyfile(p.mountpoint / "events.jsonl", args.evidence_dir / "events.jsonl")
        errors = []
        for p in reversed(pools):
            errors += p.destroy()
        try:
            if base.is_dir() and not base.is_symlink() and not any(base.iterdir()):
                base.rmdir()
        except OSError as exc:
            errors.append("base: " + str(exc))
        cleanup = {"errors": errors, "leftover_base": base.exists()}
        try:
            after = observe(temp)
            before = report.get("admission", {}).get("free_bytes")
            cleanup["host_free_after"] = after["free_bytes"]
            cleanup["host_free_delta"] = None if before is None else after["free_bytes"] - before
            cleanup["host_restored"] = (before is not None and not cleanup["leftover_base"]
                                        and before - after["free_bytes"] <= OUTSIDE_TOLERANCE)
        except (OSError, ctl.Refused) as exc:
            cleanup["host_restored"] = False
            cleanup["error"] = str(exc)
        report["cleanup"] = cleanup
        report["host_after"] = host_rows(env)
        report["result"], report["reasons"] = verdict(report)
        if report["result"] == "PHYSICAL_EVIDENCE_PASS":
            ctx = report["context"]
            report["profile_candidate"] = {
                "image_version": ctx["image_version"], "status": "CANDIDATE_ONLY",
                "pool_peak_used_bytes": report["staging"]["peak"]["pool_used_bytes"],
                "pool_peak_used_inodes": report["staging"]["peak"]["pool_used_inodes"],
                "note": "not admitted; QUALIFIED_PROFILES stays empty until owner acceptance"}
        report["report_sha256"] = canonical(report)[1]
        (args.evidence_dir / "report.json").write_text(
            json.dumps(report, sort_keys=True, indent=1) + "\n", encoding="utf-8")
        for line in report_lines(report):
            print(line, flush=True)
        print("STAGING_QUALIFICATION_RESULT", report["result"], "; ".join(report["reasons"]))
    return 0 if report["result"] == "PHYSICAL_EVIDENCE_PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
