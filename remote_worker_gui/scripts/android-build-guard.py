#!/usr/bin/env python3
"""Administrator entry for the local transient Android build guard."""
import argparse
import json
import os
from pathlib import Path

from build_handoff import Handoff, STATE_DIRECTORY
from build_admission import Adapter
from build_launcher import Launcher, Store
from build_preflight import BackupClearance, Profile
from build_systemd import Backend, trusted_entry
from build_storage import capture


def read_json(path):
    return json.loads(path.read_text())


def main(*, adapter=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    start = commands.add_parser("start")
    start.add_argument("--sha", required=True)
    start.add_argument("--write-roots", type=Path, required=True)
    start.add_argument("--disk-budgets-json", type=Path, required=True)
    start.add_argument("--profile", type=Path)
    start.add_argument("--java-home", required=True)
    start.add_argument("--storage-profile", choices=("legacy", "data-v1"))
    start.add_argument("--backup-checked-at", required=True)
    start.add_argument("--backup-clear-until", required=True)
    commands.add_parser("recover")
    commands.add_parser("cancel").add_argument("attempt")
    args = parser.parse_args()
    try:
        if args.command == "start" and type(adapter) is not Adapter:
            raise ValueError("Operational shared authority not supplied; standalone start disabled")
        if os.geteuid() != 0 or STATE_DIRECTORY.resolve(strict=True) != STATE_DIRECTORY:
            raise ValueError("a root-administered state directory is required")
        if STATE_DIRECTORY.stat().st_uid != 0:
            raise ValueError("build state directory must be root-owned")
        store = Store(STATE_DIRECTORY)
        backend = Backend(store=store)
        launcher = Launcher(store, backend)
        if args.command == "start":
            trusted_entry()
            profile = Profile(**read_json(args.profile)) if args.profile else Profile()
            paths, budgets = read_json(args.write_roots), read_json(args.disk_budgets_json)
            backup = BackupClearance.from_operator(args.backup_checked_at, args.backup_clear_until)
            if args.storage_profile is None:
                raise ValueError("Explicit storage profile required")
            storage = capture(paths, legacy=args.storage_profile == "legacy")
            handoff = Handoff(profile, paths, budgets, backup, args.java_home, storage)
            backend.profile, backend.worktree, backend.sha = profile, Path(paths["worktree"]), args.sha
            record = launcher.reserve_shared(profile, paths, backup, args.sha,
                                      disk_budgets=budgets, handoff=handoff, adapter=adapter)
        elif args.command == "cancel":
            record = launcher.cancel(args.attempt)
        else:
            record = launcher.recover()
    except (OSError, RuntimeError, ValueError, TypeError, KeyError) as exc:
        parser.exit(2, f"Build guard refused the operation: {exc}\n")
    print(json.dumps(record, sort_keys=True))
    return 3 if record and record["state"] in {"PREFLIGHT_DENIED", "UNKNOWN"} else 0


if __name__ == "__main__":
    raise SystemExit(main())
