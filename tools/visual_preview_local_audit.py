"""Dedicated-volume dry-run only. No initializer, recovery or deletion CLI."""
import json
import sys

from tools import visual_preview as vp
from tools.visual_preview_local_store import Store
from tools.visual_preview_access import load_access
from tools.visual_preview_volume import DedicatedVolume, STORE


def main():
    if len(sys.argv) != 2 or sys.argv[1] != "--dry-run":
        print("Only --dry-run is supported", file=sys.stderr)
        return 2
    try:
        access = load_access()
        access.actor(write=True)
        report = Store(STORE, volume_policy=DedicatedVolume(), access=access).dry_run()
        report["physical_retention_enforced"] = False
        report["real_capture_authorized"] = False
        report["deletion_authorized"] = False
        print(json.dumps(report, sort_keys=True))
        return 0 if not report["blocked_reasons"] else 1
    except (OSError, ValueError, KeyError, TypeError, vp.PreviewError) as exc:
        print(f"Visual Preview audit blocked: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
