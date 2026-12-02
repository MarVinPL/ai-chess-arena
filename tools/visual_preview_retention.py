"""Serialized read-only storage admission and rotation preflight (#569, 6D).

No upload or DELETE transport exists here. A successful dry-run is not permission
to mutate GitHub. All actual writers must share a trusted repository-wide
transaction gate before the physical count limit can be guaranteed.
"""
from __future__ import annotations

import argparse
import copy
import fcntl
import json
import os
import stat
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from tools import visual_preview as vp
from tools import visual_preview_gallery as gallery
from tools import visual_preview_github as gh
from tools.android_release_fingerprint import canonical_digest

LOCK_NAME = "ai-chess-arena-visual-preview.lock"
SNAPSHOT_FIELDS = {"schema", "repository", "observed_main", "receipt_inventory",
                   "missing_approved_names", "unavailable"}
INVENTORY_FIELDS = {"schema", "complete", "receipts", "protected_artifact_ids",
                    "replacement_artifact_id"}


@contextmanager
def local_lock(directory):
    """Single stable lock per trusted operator directory; never unlink the lock.

    This excludes cooperating processes on one host, not GitHub runners. The
    directory must be pre-existing, private, owner-controlled and shared by all
    local invocations. No caller-supplied lock name or symlink is accepted.
    """
    directory = Path(directory)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    dfd = os.open(directory, flags)
    fd = None
    try:
        info = os.fstat(dfd)
        vp.require(info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o700,
                   "lock directory must be private and owner-controlled")
        fd = os.open(LOCK_NAME, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK,
                     0o600, dir_fd=dfd)
        info = os.fstat(fd)
        vp.require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                   and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1,
                   "unsafe lock file")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise vp.PreviewError("another retention operation holds the local lock") from exc
        current = os.stat(LOCK_NAME, dir_fd=dfd, follow_symlinks=False)
        vp.require((current.st_dev, current.st_ino) == (info.st_dev, info.st_ino),
                   "lock inode changed")
        yield
    finally:
        if fd is not None:
            os.close(fd)
        os.close(dfd)


def snapshot(report):
    """Projection of a fresh 6C observation, not an externally trusted JSON file."""
    vp.require(report.get("deletion_authorized") is False
               and report.get("repository") == vp.REPOSITORY, "wrong observation")
    result = {k: copy.deepcopy(report[k]) for k in SNAPSHOT_FIELDS}
    return result


def assess(observation, now):
    """Recompute policy from a fully authenticated inventory, never from HTML.

    The caller must obtain this observation through 6C's live authentication
    and ZIP validation (or a synthetic fixture in a test). This function does
    not establish provenance by itself.
    """
    gallery.now_check(now)
    vp.fields(observation, SNAPSHOT_FIELDS)
    vp.require(type(observation["schema"]) is int and observation["schema"] == 1
               and observation["repository"] == vp.REPOSITORY
               and vp.valid_hex(observation["observed_main"], vp.SHA),
               "invalid storage observation")
    inv = observation["receipt_inventory"]
    vp.fields(inv, INVENTORY_FIELDS)
    rows, protected = inv["receipts"], inv["protected_artifact_ids"]
    missing, unavailable = observation["missing_approved_names"], observation["unavailable"]
    vp.require(type(inv["schema"]) is int and inv["schema"] == 1
               and type(inv["complete"]) is bool and type(rows) is list
               and len(rows) <= gallery.MAX_RECEIPTS
               and type(protected) is list and all(vp.positive(i) for i in protected)
               and len(protected) == len(set(protected))
               and type(missing) is list and all(isinstance(n,str) and n.startswith(gh.PREFIX) for n in missing)
               and len(missing) == len(set(missing))
               and type(unavailable) is list, "invalid inventory")
    for item in unavailable:
        vp.fields(item, {"artifact_id","reason"})
        vp.require(vp.positive(item["artifact_id"])
                   and item["reason"] in ("EXPIRED","UNAPPROVED","UNAVAILABLE"),
                   "invalid unavailable entry")
    for row in rows:
        gallery.validate_receipt(row, now)
    ids = [r["artifact_id"] for r in rows] + [u["artifact_id"] for u in unavailable]
    vp.require(len(ids) == len(set(ids)), "duplicate storage identity")
    complete = inv["complete"] and not missing and not unavailable
    series = []
    protected_ids = set(protected)
    counts = dict.fromkeys(gallery.PLATFORMS, 0)
    for row in rows:
        expires = gallery.validate_receipt(row, now)
        c,s = row["capture"],row["source"]
        counts[c["platform"]] += 1
        # The source release/build artifact is never a rotation target. IDs from
        # separate release-asset namespaces are not Actions artifact IDs.
        if s["artifact_id"] is not None:
            protected_ids.add(s["artifact_id"])
        series.append(gallery.VerifiedSeries(row, {}, Path("."), expires))
    keep, plan = gallery.retention_plan(series, unavailable, complete=complete,
                                       protected=protected_ids,
                                       replacement_id=inv["replacement_artifact_id"], now=now)
    # A missing approved record or expired observation may hide storage or
    # evidence. Count only known records, but block all admission if incomplete.
    valid = complete and all(now < s.expires for s in series)
    admission = {}
    for platform, count in counts.items():
        reasons = []
        if not valid:
            reasons.append("incomplete_or_expired_inventory")
        if platform != "www":
            reasons.append("producer_not_yet_qualified")
        if count >= gallery.LIMIT:
            reasons.append("no_free_storage_slot")
        if any(n > gallery.LIMIT for n in counts.values()):
            reasons.append("existing_overflow")
        admission[platform] = {"observed_verified_count": count,
                               "capacity_available": not reasons,
                               "blocked_reasons": reasons,
                               "upload_authorized": False}
    return {"schema":1,"mode":"dry-run","observation_sha256":canonical_digest(observation),
            "observed_main":observation["observed_main"],"observed_at":gallery.iso(now),
            "inventory_complete":valid,"known_counts":counts,"admission":admission,
            "keep_artifact_ids":plan["keep_artifact_ids"],
            "overflow_artifact_ids":plan["overflow_artifact_ids"],
            "candidate_artifact_ids":plan["candidate_artifact_ids"] if valid else [],
            "blocked_reasons":plan["blocked_reasons"],
            "protected_artifact_ids":sorted(protected_ids),
            "deletion_authorized":False,"global_writer_serialization_verified":False}


def revalidate(initial, fresh, candidate_id, now):
    """Recheck exact immutable metadata and policy immediately before a candidate.

    No remote write. A subsequent real operation would require an authorized
    writer and repository-wide exclusion spanning revalidation AND mutation.
    Any change, including an independently removed artifact, invalidates the
    plan. A new complete plan is required after each actual removal.
    """
    vp.require(vp.positive(candidate_id), "invalid candidate")
    old = assess(initial, now)
    new = assess(fresh, now)
    vp.require(old["observation_sha256"] == new["observation_sha256"]
               and initial == fresh, "storage or protection context changed")
    vp.require(old["inventory_complete"] and new["inventory_complete"]
               and candidate_id in old["candidate_artifact_ids"]
               and candidate_id in new["candidate_artifact_ids"]
               and candidate_id not in new["protected_artifact_ids"],
               "candidate no longer eligible")
    row = next(r for r in fresh["receipt_inventory"]["receipts"] if r["artifact_id"] == candidate_id)
    return {"artifact_id":candidate_id,"artifact_name":row["artifact_name"],
            "archive_sha256":row["archive_sha256"],"manifest_sha256":row["manifest_sha256"],
            "observation_sha256":new["observation_sha256"],
            "would_delete":True,"deletion_authorized":False}


def require_capacity(initial, fresh, platform, now):
    """Fail-closed pre-publication capacity predicate for a future gated writer.

    The caller must also hold the repository-wide writer lock and validate the
    new local series before any upload. This function never authorizes upload.
    """
    vp.require(platform in gallery.PLATFORMS, "unsupported platform")
    old, new = assess(initial, now), assess(fresh, now)
    vp.require(initial == fresh and old["observation_sha256"] == new["observation_sha256"],
               "storage or protection context changed")
    vp.require(new["admission"][platform]["capacity_available"],
               "publication capacity unavailable: " + ", ".join(new["admission"][platform]["blocked_reasons"]))
    return {"platform": platform, "observation_sha256":new["observation_sha256"],
            "would_admit":True,"upload_authorized":False}


def observe(api, catalog, workspace, now):
    """Use 6C authentication and validation; no durable duplicate gallery."""
    with tempfile.TemporaryDirectory(prefix="retention-observe-", dir=workspace) as tmp:
        _, report = gh.collect(api, catalog, Path(tmp)/"gallery", now)
        return snapshot(report)


def dry_run(api, catalog_path, lock_dir, *, clock=lambda: datetime.now(timezone.utc)):
    """Read fresh evidence under a lock, and again for every candidate.

    The catalog is independently reviewed and protected by the same local
    operator protocol. Changes are detected even if the derived policy is equal.
    Only a complete successful report is returned; no partial candidate list
    escapes on a failed second observation.
    """
    with local_lock(lock_dir):
        catalog = gallery.read_inventory(catalog_path)
        pin = canonical_digest(catalog)
        def read():
            vp.require(canonical_digest(gallery.read_inventory(catalog_path)) == pin,
                       "trust or protection catalog changed")
            value = observe(api, catalog, lock_dir, clock())
            vp.require(canonical_digest(gallery.read_inventory(catalog_path)) == pin,
                       "trust or protection catalog changed")
            return value
        initial = read()
        plan = assess(initial, clock())
        checks = []
        # For an over-limit inventory, reauthenticate every prospective target,
        # its replacement and all other series. Do not execute or queue deletion.
        for aid in plan["candidate_artifact_ids"]:
            fresh = read()
            checks.append(revalidate(initial, fresh, aid, clock()))
        # Even with no targets, do not report available capacity from stale data.
        final = read()
        vp.require(final == initial, "storage or protection context changed")
        latest = assess(final, clock())
        vp.require(latest["candidate_artifact_ids"] == plan["candidate_artifact_ids"]
                   and latest["admission"] == plan["admission"],
                   "retention decision changed during dry-run")
        latest.update(trust_catalog_sha256=pin,revalidated_candidates=checks,
                      local_serialization=True,
                      physical_limit_enforced=False)
        return latest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trust", required=True, type=Path)
    parser.add_argument("--lock-dir", required=True, type=Path,
                        help="existing 0700 trusted operator directory, shared by local invocations")
    args = parser.parse_args()
    print(json.dumps(dry_run(gh.GitHub(), args.trust, args.lock_dir), sort_keys=True))


if __name__ == "__main__":
    main()
