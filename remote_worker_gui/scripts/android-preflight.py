#!/usr/bin/env python3
"""Read-only prerequisite and disk-capacity check for Android APK builds."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import argparse
from datetime import datetime, timezone
from build_preflight import BackupClearance, GIB, Profile, collect, evaluate

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--profile", type=Path, help="JSON resource profile")
parser.add_argument("--write-roots", type=Path, help="JSON mapping of all build write roots")
parser.add_argument("--disk-budgets-json", type=Path, help="JSON mapping of all write roots to byte budgets")
parser.add_argument("--backup-checked-at", help="time the operator checked the OVH window (ISO 8601 with offset)")
parser.add_argument("--backup-clear-until", help="Operator-confirmed OVH clearance, ISO 8601 with offset")
args = parser.parse_args()

ROOT = Path(__file__).resolve().parents[1]
config = json.loads((ROOT / 'src-tauri' / 'tauri.conf.json').read_text())
package = json.loads((ROOT / 'package.json').read_text())
if config['identifier'] != 'pl.marvin.aichessarena.worker' or package['version'] != config['version']:
    raise SystemExit('FAIL: application identifier/version mismatch')
print('Application:', config['identifier'], 'version', config['version'])
checks = {name: bool(shutil.which(binary)) for name, binary in (
    ('Node.js', 'node'), ('npm', 'npm'), ('Rust cargo', 'cargo'),
    ('Java JDK', 'javac'), ('APK signing tools', 'apksigner'))}
sdk = next((Path(value) for name in ('ANDROID_HOME', 'ANDROID_SDK_ROOT')
            if (value := os.environ.get(name)) and Path(value).is_dir()), None)
checks['Android SDK'] = sdk is not None and (sdk / 'platforms').is_dir()
sys.path.insert(0, str(ROOT.parent / "scripts"))
RESERVE = 10_000_000_000
try:
    from native_android_toolchain import observe, RESERVE
    if sdk is None:
        raise ValueError("missing SDK")
    observe(sdk)
    checks["Android NDK / CMake / Ninja"] = True
except (ImportError, OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
    checks["Android NDK / CMake / Ninja"] = False
    print("Native toolchain not qualified:", exc)
checks['Rust Android target'] = False
if shutil.which('rustup'):
    result = subprocess.run(['rustup', 'target', 'list', '--installed'],
                            capture_output=True, text=True, timeout=10, check=False)
    checks['Rust Android target'] = result.returncode == 0 and "aarch64-linux-android" in result.stdout.splitlines()
for name, ready in checks.items():
    print(f'{name}: {"OK" if ready else "MISSING"}')
if not all(checks.values()):
    print('NOT READY: missing free Android build dependencies; no APK built')
    sys.exit(2)
free_bytes = shutil.disk_usage(ROOT).free
print(f"Free disk: {free_bytes} bytes")
# Conservative safety margin for production VPS; no files are deleted.
if free_bytes < RESERVE:
    print("BLOCKED: less than 10000000000 bytes free; do not install or build")
    sys.exit(3)
try:
    if not all((args.write_roots, args.disk_budgets_json,
                args.backup_checked_at, args.backup_clear_until)):
        raise ValueError("explicit write roots, disk budgets and backup clearance required")
    profile = Profile(**json.loads(args.profile.read_text())) if args.profile else Profile()
    roots = json.loads(args.write_roots.read_text())
    budgets = json.loads(args.disk_budgets_json.read_text())
    worktree = Path(roots["worktree"]).resolve(strict=True)
    if worktree != ROOT.parent.resolve(strict=True):
        raise ValueError("project write root mismatch")
    clearance = BackupClearance.from_operator(args.backup_checked_at, args.backup_clear_until)
    snapshot = collect(profile, roots, clearance, disk_budgets=budgets)
    primary = next(fs for fs in snapshot.filesystems if fs.primary)
    print(f'Free worktree disk: {primary.available / GIB:.1f} GiB')
    errors = evaluate(profile, snapshot, datetime.now(timezone.utc))
    # Keep the application directory check if it sits on another mount.
    if ROOT.stat().st_dev != primary.device and shutil.disk_usage(ROOT).free < profile.disk_min:
        errors += ("application_filesystem",)
except (OSError, ValueError, TypeError, AttributeError, IndexError, KeyError, StopIteration, OverflowError) as exc:
    print("BLOCKED: missing or invalid admission evidence:", type(exc).__name__)
    sys.exit(3)
if errors:
    print("BLOCKED:", ", ".join(errors))
    sys.exit(3)
print("Preflight passed; launcher must recheck effective unit limits before build")
