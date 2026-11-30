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
from build_preflight import Profile, collect, evaluate

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--profile", type=Path, help="JSON resource profile")
parser.add_argument("--write-roots", type=Path, help="JSON mapping of all build write roots")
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
ndk = Path(os.environ['NDK_HOME']) if os.environ.get('NDK_HOME') else None
if ndk is None and sdk is not None and (sdk / 'ndk').is_dir():
    ndk = next((item for item in (sdk / 'ndk').iterdir() if item.is_dir()), None)
checks['Android NDK'] = bool(ndk and (ndk / 'toolchains' / 'llvm').is_dir())
checks['Rust Android target'] = False
if shutil.which('rustup'):
    result = subprocess.run(['rustup', 'target', 'list', '--installed'],
                            capture_output=True, text=True, timeout=10, check=False)
    checks['Rust Android target'] = result.returncode == 0 and any(
        target in result.stdout.splitlines() for target in
        ('aarch64-linux-android',))
for name, ready in checks.items():
    print(f'{name}: {"OK" if ready else "MISSING"}')
free_gib = shutil.disk_usage(ROOT).free / (1024 ** 3)
print(f'Free disk: {free_gib:.1f} GiB')
# Conservative safety margin for production VPS; no files are deleted.
if free_gib < 10:
    print('BLOCKED: less than 10 GiB free; do not install SDK/NDK and build caches on this VPS')
    sys.exit(3)
if not all(checks.values()):
    print('NOT READY: missing free Android build dependencies; no APK built')
    sys.exit(2)
try:
    if not args.write_roots or not args.backup_clear_until:
        raise ValueError("explicit write roots and backup clearance required")
    profile = Profile(**json.loads(args.profile.read_text())) if args.profile else Profile()
    roots = json.loads(args.write_roots.read_text())
    if Path(roots["worktree"]).resolve(strict=True) != ROOT.parent.resolve(strict=True):
        raise ValueError("project write root mismatch")
    clearance = datetime.fromisoformat(args.backup_clear_until)
    errors = evaluate(profile, collect(profile, roots, clearance), datetime.now(timezone.utc))
except (OSError, ValueError, TypeError, KeyError, StopIteration, OverflowError) as exc:
    print("BLOCKED: missing or invalid admission evidence:", type(exc).__name__)
    sys.exit(3)
if errors:
    print("BLOCKED:", ", ".join(errors))
    sys.exit(3)
print("Preflight passed; launcher must recheck effective unit limits before build")
