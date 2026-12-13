"""Read-only HS/NQ observations, never a capacity or native-tool admission.

The scan limits bound observation work only. They are NOT qualified setup,
reclaim or build budgets. No network, binary execution, copying or deletion.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import time

# One shared observation deadline and bounded per-tree/global work.
MAX_SECONDS = 420
MAX_ENTRIES = 600_000
MAX_TREE_ENTRIES = 200_000
MAX_HASH_BYTES = 12_000_000_000
MAX_DEPTH = 64
MAX_PACKAGES = 128
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC


def canonical_json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


class ScanLimit(ValueError):
    pass


class Budget:
    def __init__(self):
        self.deadline = time.monotonic() + MAX_SECONDS
        self.entries = 0
        self.hashed_bytes = 0

    def check(self):
        if time.monotonic() >= self.deadline:
            raise ScanLimit("observation deadline")

    def entry(self):
        self.check()
        if self.entries >= MAX_ENTRIES:
            raise ScanLimit("global entry limit")
        self.entries += 1

    def hash_bytes(self, n):
        self.check()
        if self.hashed_bytes + n > MAX_HASH_BYTES:
            raise ScanLimit("global hash byte limit")
        self.hashed_bytes += n


def signature(s):
    # atime is intentionally excluded: reading may update it.
    return (s.st_dev, s.st_ino, s.st_mode, s.st_uid, s.st_gid, s.st_nlink,
            s.st_size, s.st_blocks, s.st_mtime_ns, s.st_ctime_ns)


def canonical_directory(path):
    if not path.is_absolute() or path != path.resolve(strict=True) or not path.is_dir():
        raise ValueError("noncanonical directory")
    return path


def tree_inventory(root, mountpoints, budget, *, hash_content=False, selected=()):
    """Bounded fd-relative traversal; no symlink or nested-mount traversal.

    st_blocks is counted once per device/inode within this tree. It is not
    reclaimable space (hard links, reflinks and filesystem metadata matter).
    Only a complete, stable observation receives a content manifest digest.
    """
    root = Path(root)
    out = {"path": str(root), "status": "UNKNOWN", "decision": "HOLD",
           "reclaim_credit": 0, "entries": 0, "regular": 0, "directories": 0,
           "symlinks": 0, "absolute_or_escaping_links": 0, "hardlink_entries": 0,
           "unique_inodes": 0, "logical_regular_bytes": 0,
           "observed_allocated_bytes": 0, "owners": {},
           "nested_mounts_skipped": 0, "special_entries": 0,
           "selected": {}, "content_manifest_schema": "HS-tree-v1", "content_manifest_sha256": None}
    seen = {}
    manifest = hashlib.sha256()
    wanted = set(selected)
    incomplete = set()
    mountpoints = set(mountpoints)

    def visit(fd, path, rel, s, depth):
        budget.check()
        if depth > MAX_DEPTH:
            raise ScanLimit("directory depth limit")
        if out["entries"] >= MAX_TREE_ENTRIES:
            raise ScanLimit("tree entry limit")
        out["entries"] += 1
        if s.st_dev != device or (rel != "." and path in mountpoints):
            out["nested_mounts_skipped"] += 1
            incomplete.add("nested mount/device boundary")
            return
        key = (s.st_dev, s.st_ino)
        owner = f"{s.st_uid}:{s.st_gid}"
        if owner not in out["owners"] and len(out["owners"]) >= 128:
            raise ScanLimit("owner count limit")
        out["owners"][owner] = out["owners"].get(owner, 0) + 1
        previous = seen.get(key)
        if previous is None:
            seen[key] = (rel, signature(s), None)
            out["unique_inodes"] += 1
            out["observed_allocated_bytes"] += s.st_blocks * 512
        elif previous[1] != signature(s):
            raise ValueError("inode changed during observation")
        record = {"path": rel, "mode": stat.S_IMODE(s.st_mode)}
        if stat.S_ISDIR(s.st_mode):
            out["directories"] += 1
            record["kind"] = "dir"
            if hash_content:
                manifest.update(canonical_json(record) + b"\n")
            names = []
            with os.scandir(fd) as entries:
                for entry in entries:
                    budget.entry()
                    if out["entries"] + len(names) >= MAX_TREE_ENTRIES:
                        raise ScanLimit("tree entry limit")
                    names.append(entry.name)
            for name in sorted(names):
                budget.check()
                child = path / name
                rel_child = name if rel == "." else rel + "/" + name
                cs = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if child in mountpoints or cs.st_dev != device:
                    out["nested_mounts_skipped"] += 1
                    incomplete.add("nested mount/device boundary")
                    continue
                if stat.S_ISDIR(cs.st_mode):
                    cfd = os.open(name, DIR_FLAGS, dir_fd=fd)
                    try:
                        if signature(os.fstat(cfd)) != signature(cs):
                            raise ValueError("directory changed during observation")
                        visit(cfd, child, rel_child, cs, depth+1)
                    finally:
                        os.close(cfd)
                else:
                    visit_entry(fd, name, child, rel_child, cs, depth+1)
            if signature(os.fstat(fd)) != signature(s):
                raise ValueError("directory changed during observation")
        else:
            raise ValueError("unexpected root type")

    def visit_entry(fd, name, path, rel, s, depth):
        budget.check()
        if depth > MAX_DEPTH or out["entries"] >= MAX_TREE_ENTRIES:
            raise ScanLimit("tree entry/depth limit")
        out["entries"] += 1
        key = (s.st_dev, s.st_ino)
        owner = f"{s.st_uid}:{s.st_gid}"
        if owner not in out["owners"] and len(out["owners"]) >= 128:
            raise ScanLimit("owner count limit")
        out["owners"][owner] = out["owners"].get(owner, 0) + 1
        previous = seen.get(key)
        if previous is None:
            seen[key] = (rel, signature(s), None)
            out["unique_inodes"] += 1
            out["observed_allocated_bytes"] += s.st_blocks * 512
        elif previous[1] != signature(s):
            raise ValueError("inode changed during observation")
        record = {"path": rel, "mode": stat.S_IMODE(s.st_mode)}
        if stat.S_ISREG(s.st_mode):
            out["regular"] += 1
            out["logical_regular_bytes"] += s.st_size
            record.update(kind="file", size=s.st_size)
            if s.st_nlink > 1:
                out["hardlink_entries"] += 1
            if previous is not None:
                record["hardlink_to"] = previous[0]
            if hash_content:
                if previous is not None and previous[2] is not None:
                    digest = previous[2]
                else:
                    f = os.open(name, FILE_FLAGS, dir_fd=fd)
                    try:
                        if signature(os.fstat(f)) != signature(s):
                            raise ValueError("file changed before hash")
                        h = hashlib.sha256()
                        count = 0
                        while True:
                            budget.check()
                            data = os.read(f, 1024*1024)
                            if not data:
                                break
                            count += len(data)
                            budget.hash_bytes(len(data))
                            if count > s.st_size:
                                raise ValueError("file grew during hash")
                            h.update(data)
                        if count != s.st_size or signature(os.fstat(f)) != signature(s):
                            raise ValueError("file changed during hash")
                        digest = h.hexdigest()
                        seen[key] = (rel, signature(s), digest)
                    finally:
                        os.close(f)
                record["sha256"] = digest
        elif stat.S_ISLNK(s.st_mode):
            out["symlinks"] += 1
            target = os.readlink(name, dir_fd=fd)
            record.update(kind="symlink", target=target)
            # Lexical classification only, not validation of a chain.
            if os.path.isabs(target) or not Path(os.path.normpath(path.parent / target)).is_relative_to(root):
                out["absolute_or_escaping_links"] += 1
                incomplete.add("absolute or escaping symlink")
        else:
            out["special_entries"] += 1
            incomplete.add("special filesystem entry")
            record["kind"] = "special"
        if signature(os.stat(name, dir_fd=fd, follow_symlinks=False)) != signature(s):
            raise ValueError("entry changed during observation")
        if hash_content:
            manifest.update(canonical_json(record) + b"\n")
        if rel in wanted:
            out["selected"][rel] = {k: v for k, v in record.items()
                                    if k not in ("path", "target")}

    root_seen = False
    try:
        # Distinguish a missing path from permission or symlink failures.
        initial = root.lstat()
        root_seen = True
        canonical_directory(root)
        device = initial.st_dev
        out.update(device=device, root_uid=initial.st_uid, root_gid=initial.st_gid,
                   root_mode=stat.S_IMODE(initial.st_mode), root_is_mount=root in mountpoints)
        budget.entry()
        fd = os.open(root, DIR_FLAGS)
        try:
            if signature(os.fstat(fd)) != signature(initial):
                raise ValueError("root changed during observation")
            visit(fd, root, ".", initial, 0)
        finally:
            os.close(fd)
        if signature(root.lstat()) != signature(initial):
            raise ValueError("root changed during observation")
        out["status"] = "PARTIAL" if incomplete else "OBSERVED"
        if hash_content and not incomplete:
            out["content_manifest_sha256"] = manifest.hexdigest()
    except FileNotFoundError:
        out["status"] = "PARTIAL" if root_seen else "ABSENT"
        incomplete.add("missing path or entry")
    except ScanLimit as exc:
        out["status"] = "PARTIAL"
        incomplete.add(str(exc))
    except (OSError, ValueError, RuntimeError):
        out["status"] = "PARTIAL"
        incomplete.add("unreadable, noncanonical or unstable entry")
    out["reasons"] = sorted(incomplete)
    return out


def package_metadata(path, mountpoints, device):
    """Read only bounded known source.properties fields, never execute a tool."""
    record = {"path": str(path), "status": "UNKNOWN"}
    try:
        canonical_directory(path)
        if path in mountpoints or path / "source.properties" in mountpoints or path.stat().st_dev != device:
            raise ValueError("metadata mount boundary")
        root_fd = os.open(path, DIR_FLAGS)
        try:
            if os.fstat(root_fd).st_dev != device:
                raise ValueError("metadata device changed")
            fd = os.open("source.properties", FILE_FLAGS, dir_fd=root_fd)
            try:
                s = os.fstat(fd)
                if s.st_dev != device or not stat.S_ISREG(s.st_mode) or not 0 < s.st_size <= 65536:
                    raise ValueError("unknown metadata type or size")
                with os.fdopen(os.dup(fd), "rb") as stream:
                    data = stream.read(65537)
                if len(data) != s.st_size or signature(os.fstat(fd)) != signature(s):
                    raise ValueError("metadata changed")
            finally:
                os.close(fd)
        finally:
            os.close(root_fd)
        props = {}
        for line in data.decode("utf-8").splitlines():
            key, sep, value = line.partition("=")
            key, value = key.strip(), value.strip()
            if key in ("Pkg.Revision", "AndroidVersion.ApiLevel", "AndroidVersion.MinorApiLevel",
                       "AndroidVersion.ExtensionLevel", "AndroidVersion.IsBaseSdk", "AndroidVersion.PreviewSdkInt"):
                if not sep or key in props or not re.fullmatch(r"[A-Za-z0-9._ -]{1,80}", value):
                    raise ValueError("unknown metadata field")
                props[key] = value
        if "Pkg.Revision" not in props:
            raise ValueError("missing package revision")
        record.update(status="OBSERVED", properties=props, sha256=hashlib.sha256(data).hexdigest())
    except (OSError, ValueError, RuntimeError):
        record["reason"] = "absent or unqualified metadata"
    return record


def sdk_inventory(sdk, budget, mountpoints):
    packages, candidates, issues = [], [], []
    device = sdk.stat().st_dev
    required = {"ndk": {"30.0.16248370": "30.0.16248370"},
                "platforms": {"android-36": "2", "android-37.2": "2"},
                "build-tools": {"36.0.0": "36.0.0", "37.0.0": "37.0.0"},
                "cmdline-tools": {"24.0": "24.0"}, "cmake": {}}
    for family, keep in required.items():
        observed = set()
        path = sdk / family
        try:
            canonical_directory(path)
            if path in mountpoints or path.stat().st_dev != device:
                raise ValueError("SDK family mount boundary")
            names = []
            with os.scandir(path) as entries:
                for entry in entries:
                    budget.entry()
                    if len(names) >= MAX_PACKAGES:
                        raise ScanLimit("package count limit")
                    names.append(entry.name)
            for name in sorted(names):
                budget.check()
                if not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", name) or name in (".", ".."):
                    issues.append(family + ": unqualified package name")
                    continue
                p = path / name
                item = package_metadata(p, mountpoints, device)
                observed.add(name)
                item.update(family=family, name=name, required=name in keep)
                if name in keep:
                    item["expected_revision"] = keep[name]
                    item["revision_matches"] = item.get("properties", {}).get("Pkg.Revision") == keep[name]
                    if family == "platforms" and name == "android-37.2":
                        item["platform_metadata_matches"] = all(item.get("properties", {}).get(k) == v
                            for k, v in {"AndroidVersion.ApiLevel": "37.2",
                                         "AndroidVersion.ExtensionLevel": "24",
                                         "AndroidVersion.PreviewSdkInt": "0"}.items())
                packages.append(item)
                # Only versioned SDK/NDK candidates; unknown versions get no
                # credit and remain protected against any future deletion.
                versioned = (re.fullmatch(r"\d+\.\d+\.\d+", name) if family == "ndk"
                             else re.fullmatch(r"android-\d+(?:\.\d+)?", name))
                if family in ("ndk", "platforms") and name not in keep and versioned:
                    candidates.append(p)
        except (OSError, ValueError, RuntimeError):
            issues.append(family + ": missing or incomplete inventory")
        for name in sorted(set(keep) - observed):
            packages.append({"path": str(path / name), "family": family, "name": name,
                             "required": True, "status": "NOT_OBSERVED",
                             "expected_revision": keep[name], "revision_matches": False})
    platform = dict(package_metadata(sdk / "platform-tools", mountpoints, device),
                    family="platform-tools", name="platform-tools", required=True,
                    expected_revision="37.0.3")
    platform["revision_matches"] = platform.get("properties", {}).get("Pkg.Revision") == "37.0.3"
    packages.append(platform)
    return packages, candidates, issues


def tool_paths():
    result = {}
    for name in ("git", "python3", "node", "npm", "npx", "java", "javac", "rustc", "cargo",
                 "cmake", "ninja", "sdkmanager", "android", "adb"):
        value = shutil.which(name)
        try:
            p = Path(value).resolve(strict=True) if value else None
            if p is None or not p.is_file():
                raise ValueError("missing tool")
            result[name] = {"status": "OBSERVED_PATH_ONLY", "path": str(p)}
        except (OSError, ValueError, RuntimeError):
            result[name] = {"status": "UNKNOWN"}
    return result


def ndk_inventory(sdk, mountpoints, budget, native):
    root = sdk / "ndk" / native.NDK
    names = set(native.NDK_INPUTS)
    names.update(native.LLVM + "/bin/" + n for n in ("clang", "clang++", "ld.lld", "llvm-nm", "llvm-readelf"))
    for api in (24, 31):
        names.update(native.LLVM + f"/bin/aarch64-linux-android{api}-{n}" for n in ("clang", "clang++"))
        names.add(native.LLVM + f"/sysroot/usr/lib/aarch64-linux-android/{api}/libc.so")
    tree = tree_inventory(root, mountpoints, budget, hash_content=True, selected=names)
    matched = {name: tree["selected"].get(name, {}).get("sha256") == digest
               for name, digest in native.NDK_INPUTS.items()}
    return {"version_expected": native.NDK, "tree": tree, "pinned_inputs_match": matched,
            "selected_paths_present": {name: name in tree["selected"] for name in sorted(names)},
            "archive_reference": {"size": native.ARCHIVES["ndk"][1],
                                  "sha256": native.ARCHIVES["ndk"][2], "sha1": native.NDK_SHA1},
            "archive_tree_manifest": None, "qualification": "HOLD",
            "checks": {
                "NQ01": "OBSERVED_PIN_MATCH" if matched.get("source.properties") else "HOLD",
                "NQ02": "OBSERVED" if tree["status"] == "OBSERVED" else "HOLD",
                "NQ03": "OBSERVED" if tree["content_manifest_sha256"] else "HOLD",
                "NQ04": "HOLD_NO_REFERENCE_TREE",
                "NQ05": "HOLD_LINK_AND_MODE_COMPARISON",
                "NQ06": "HOLD_EXECUTABLE_AND_SYSROOT_QUALIFICATION",
                "NQ07": "HOLD_API_RUNTIME",
                "NQ08": "HOLD_NO_REFERENCE_TREE",
                "NQ09": "HOLD_FINGERPRINT_INTEGRATION",
                "NQ10": "SOURCE_READ_ONLY",
            }}


def synthetic_report(env, sha, rows, admission, native):
    """Called after the existing exact hosted/cache context gate."""
    if env.get("ARENA_HOSTED_MODE") != "synthetic":
        raise ValueError("synthetic mode required")
    budget = Budget()
    mounts_before = admission.mounts()
    mountpoints = {m[3] for m in mounts_before}
    sdk = Path(rows["sdk"]["path"])
    initial_ok = True
    try:
        admission.admit(rows)
    except ValueError:
        initial_ok = False
    candidates = []
    if initial_ok:
        ndk = ndk_inventory(sdk, mountpoints, budget, native)
        packages, sdk_candidates, package_issues = sdk_inventory(sdk, budget, mountpoints)
        protected = [Path(row["path"]) for row in rows.values()]
        for path in map(Path, admission.CANDIDATES):
            if any(path == p or path in p.parents or p in path.parents for p in protected):
                candidates.append({"path": str(path), "status": "PROTECTED", "decision": "HOLD",
                                   "reclaim_credit": 0})
            else:
                candidates.append(tree_inventory(path, mountpoints, budget))
        # SDK candidate scope is exact child versions, never the SDK root or
        # required NDK/platform directories. Still no claim of safe deletion.
        for path in sdk_candidates:
            if any(path == p or path in p.parents or (p != sdk and p in path.parents) for p in protected):
                candidates.append({"path": str(path), "status": "PROTECTED", "decision": "HOLD",
                                   "reclaim_credit": 0})
            else:
                candidates.append(tree_inventory(path, mountpoints, budget))
        tools = tool_paths()
    else:
        ndk = {"qualification": "HOLD", "tree": {"status": "NOT_OBSERVED", "content_manifest_sha256": None},
               "checks": {f"NQ{i:02}": "HOLD_INITIAL_RESERVE" for i in range(1,11)}}
        packages, tools = [], {}
        package_issues = ["initial reserve refusal; no tree scans"]
    after = admission.resource_rows(env)
    mounts_stable = mounts_before == admission.mounts()
    roles_stable = all(all(rows[k][f] == after[k][f] for f in ("device", "path", "mount_id",
                           "mountpoint", "mount_root", "block_bytes")) for k in rows)
    reserve_ok, bootstrap_ok = True, True
    try:
        admission.admit(after)
    except ValueError:
        reserve_ok = False
    try:
        admission.admit(after, bootstrap=True)
    except ValueError:
        bootstrap_ok = False
    stable = mounts_stable and roles_stable
    reserve_ok = reserve_ok and initial_ok
    measured = all(c["status"] in ("OBSERVED", "ABSENT") for c in candidates)
    # PASS here is only an actual context or resource observation; no claim
    # of authorization or whole-job side effects before job completion.
    checks = {
        "HS01": "OBSERVED_CONTEXT", "HS02": "OBSERVED_CONTEXT", "HS03": "OBSERVED_CONTEXT",
        "HS04": "OBSERVED_CONTEXT", "HS05": "OBSERVED_CONTEXT",
        "HS06": "OBSERVED" if stable else "HOLD",
        "HS07": "OBSERVED" if reserve_ok and stable else "HOLD",
        "HS08": "OBSERVED_PATHS" if tools and all(t["status"] != "UNKNOWN" for t in tools.values()) else "PARTIAL",
        "HS09": "OBSERVED" if not package_issues else "PARTIAL",
        "HS10": "OBSERVED" if measured and not package_issues and stable else "PARTIAL",
        "HS11": "OBSERVED" if ndk["tree"]["content_manifest_sha256"] and stable else "HOLD",
        "HS12": "OBSERVED_METADATA" if packages and not package_issues and all(
            p["status"] == "OBSERVED" and p.get("revision_matches", True) and p.get("platform_metadata_matches", True)
            for p in packages) else "PARTIAL",
        "HS13": "OBSERVED_SUFFICIENT" if bootstrap_ok and stable else "HOLD",
        "HS14": "SOURCE_READ_ONLY_JOB_PROOF_PENDING",
        "HS15": "CACHE_MODE_OBSERVED_JOB_PROOF_PENDING",
        "HS16": "OBSERVED" if reserve_ok and stable else "HOLD",
    }
    report = {"contract": "HostedSyntheticQualificationV1", "schema": 1,
              "repository": env["GITHUB_REPOSITORY"], "ref": env["GITHUB_REF"], "sha": sha,
              "workflow_sha": env["GITHUB_WORKFLOW_SHA"], "workflow_ref": env["GITHUB_WORKFLOW_REF"],
              "run_id": env["GITHUB_RUN_ID"], "attempt": 1, "image_os": env["ImageOS"],
              "image_version": env["ImageVersion"], "cache_mode": env["ACTIONS_CACHE_MODE"],
              "checks": checks, "resources_before": rows, "resources_after": after,
              "mounts_stable": mounts_stable, "resource_roles_stable": roles_stable, "initial_reserve_ok": initial_ok,
              "reserve_bytes": admission.RESERVE, "bootstrap_bytes": admission.BOOTSTRAP,
              "snapshot_bytes": admission.SNAPSHOT, "bootstrap_capacity_observed": bootstrap_ok and stable,
              "reclaim_credit": 0, "capacity_profile": "HOLD", "execution": "HOLD",
              "ndk": ndk, "packages": packages, "package_issues": package_issues,
              "tools": tools, "candidates": candidates,
              "observation_work": {"entries": budget.entries, "hashed_bytes": budget.hashed_bytes}}
    report["report_sha256"] = hashlib.sha256(canonical_json(report)).hexdigest()
    return report, reserve_ok and stable

def report_lines(report):
    payload = canonical_json(report).decode("ascii")
    if len(payload) > 512_000:
        raise ScanLimit("report byte limit")
    chunks = [payload[i:i+8000] for i in range(0, len(payload), 8000)]
    yield "HOSTED_SYNTHETIC_REPORT_BEGIN " + report["report_sha256"] + " " + str(len(chunks))
    for index, chunk in enumerate(chunks, 1):
        yield f"HOSTED_SYNTHETIC_REPORT_PART {index}/{len(chunks)} {chunk}"
    yield "HOSTED_SYNTHETIC_REPORT_END " + report["report_sha256"]
