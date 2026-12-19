"""Worker build policy: Windows/Android selective, Linux/macOS paused."""
from pathlib import Path
from fnmatch import fnmatchcase
import os
import re
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/worker-multiplatform.yml"
NOTE = ROOT / "docs/worker-build-platforms.md"


def test_only_windows_resumes_without_deleting_linux_job():
    src = WORKFLOW.read_text(encoding="utf-8")
    assert "false && needs.detect.outputs.linux == 'true'" in src
    assert "false && needs.detect.outputs.windows" not in src
    assert "  linux:\n    needs: detect" in src
    assert "  windows:\n    needs: detect" in src
    assert "    if: needs.detect.outputs.worker_source == 'true' && needs.detect.outputs.windows == 'true'" in src
    assert "Build Linux executable" in src
    assert "Build Windows executable" in src
    assert "  macos:" not in src
    assert "runs-on: macos-" not in src


def test_android_remains_active_and_requires_real_source_changes():
    src = WORKFLOW.read_text(encoding="utf-8")
    assert "  android:\n    needs: detect" in src
    assert "  android_main:\n    needs: detect" in src
    assert "github.event_name == 'pull_request'" in src
    assert "(github.event_name == 'push' || github.event_name == 'workflow_dispatch') && github.ref == 'refs/heads/main'" in src
    assert "    paths:" in src
    assert src.count("  workflow_dispatch:") == 1
    assert "scripts/android_manual_ci_guard.sh" in src
    assert "remote_worker_gui/src-tauri/gen/android/**" in src


def parse_paths(src):
    triggers = src.split("\npermissions:", 1)[0]
    groups = {}
    for event in ("push", "pull_request"):
        section = triggers.split(f"  {event}:\n", 1)[1].split("\n  pull_request:", 1)[0]
        groups[event] = re.findall(r"^      - '([^']+)'$", section, re.M)
    raw = src.split("          filters: |\n", 1)[1].split("      - name: Select", 1)[0]
    filters = {name: re.findall(r"'([^']+)'", block) for name, block in
               re.findall(r"^            (\w+):\n((?:              - .*\n)+)", raw, re.M)}
    return groups, filters


def test_event_paths_equal_enabled_platform_filter_union():
    events, filters = parse_paths(WORKFLOW.read_text(encoding="utf-8"))
    expected = set(filters["shared"] + filters["windows"] + filters["android"])
    assert set(events["push"]) == set(events["pull_request"]) == expected
    assert not expected.intersection(filters["linux"])


@pytest.mark.parametrize("path,trigger,windows,android", [
    ("remote_worker_gui/src-tauri/icons/icon.ico", True, True, False),
    ("remote_worker_gui/src-tauri/gen/windows/a.rc", True, True, False),
    ("remote_worker_gui/src-tauri/windows/a/b.rs", True, True, False),
    ("remote_worker_gui/src-tauri/tauri.windows.conf.json", True, True, False),
    ("scripts/cargo_cache_policy.py", True, True, False),
    ("scripts/cargo_cache_key.py", True, True, False),
    ("remote_worker_gui/src-tauri/src/lib.rs", True, True, True),
    ("remote_worker_gui/src-tauri/src/android_update_coordinator.rs", True, True, True),
    ("remote_worker_gui/public/index.html", True, True, True),
    ("remote_worker_gui/package-lock.json", True, True, True),
    ("remote_worker_gui/src-tauri/icons/android-pawn.svg", True, False, True),
    ("remote_worker_gui/android/bridge.cpp", True, False, True),
    ("remote_worker_gui/src-tauri/gen/android/a.kt", True, False, True),
    ("remote_worker_gui/src-tauri/icons/32x32.png", False, False, False),
    ("remote_worker_gui/src-tauri/gen/linux/a", False, False, False),
    ("remote_worker_gui/src-tauri/gen/macos/a", False, False, False),
    ("index.html", False, False, False),
    ("docs/worker-build-platforms.md", False, False, False),
    (".github/workflows/worker-multiplatform.yml", True, False, True),
    (".github/workflows/android-worker-apk.yml", True, False, True),
    (".github/workflows/docs-check.yml", False, False, False),
    ("tests/test_worker_desktop_build_pause.py", False, False, False),
])
def test_platform_routing(path, trigger, windows, android, tmp_path):
    src = WORKFLOW.read_text(encoding="utf-8")
    events, filters = parse_paths(src)
    for paths in events.values():
        assert any(fnmatchcase(path, p) for p in paths) is trigger
    env = {name.upper(): str(any(fnmatchcase(path, p) for p in paths)).lower()
           for name, paths in filters.items()}
    select = src.split("      - name: Select only changed platforms\n", 1)[1]
    script = select.split("        run: |\n", 1)[1].split("\n\n  linux:", 1)[0]
    output = tmp_path / "github-output"
    subprocess.run(["bash", "-e", "-c", script], check=True,
                   env={**os.environ, **env, "GITHUB_OUTPUT": str(output)})
    selected = dict(line.split("=", 1) for line in output.read_text().splitlines())
    assert selected["windows"] == str(windows).lower()
    assert selected["android"] == str(android).lower()


def test_windows_unsigned_build_and_upload_scope_unchanged():
    src = WORKFLOW.read_text(encoding="utf-8")
    windows = src.split("\n  windows:\n", 1)[1].split("\n  android:\n", 1)[0]
    assert "runs-on: windows-2022" in windows
    assert "npm ci" in windows and r".\node_modules\.bin\tauri.cmd build --no-bundle -- --bin ai-chess-arena-worker" in windows
    assert "Get-FileHash" in windows and "SHA256SUMS" in windows
    assert "name: worker-windows-unsigned" in windows
    assert "if: github.event_name == 'push' && github.ref == 'refs/heads/main'" in windows
    assert "secrets." not in windows and "contents: write" not in windows


def test_decision_and_reactivation_instructions_are_recorded():
    note = NOTE.read_text(encoding="utf-8")
    for phrase in ("2026-11-22", "Android ARM64", "Linux", "Windows", "Issue #225", "Issue #381"):
        assert phrase in note
    assert "How to resume desktop builds" in note


def test_windows_exports_only_worker_tree_and_pinned_setup_inputs():
    job = WORKFLOW.read_text().split("\n  windows:\n", 1)[1].split("\n  android:\n", 1)[0]
    assert "actions/checkout@" not in job
    assert 'test "$(git rev-parse FETCH_HEAD)" = "$GITHUB_SHA"' in job
    assert 'git rev-parse --verify "$GITHUB_SHA:remote_worker_gui"' in job
    assert 'git archive --format=tar --prefix=remote_worker_gui/ "$tree"' in job
    assert job.index("git update-index") < job.index("submodule update")
    assert job.index("python scripts/verify_cached_setup_node.py") < job.index("uses: ./.github/actions/setup-node")
    assert "0x8664" in job and "Get-AuthenticodeSignature" in job
    assert "retention-days: 90" in job


def test_rust_cache_pin_on_active_paths_only():
    pin = "swatinem/rust-cache@d1527c8f67ef9af357290475d4af4b0fab8f12e0"
    workflows = WORKFLOW.parent
    src = WORKFLOW.read_text(encoding="utf-8")
    linux, windows = src.split("\n  linux:\n", 1)[1].split("\n  windows:\n", 1)
    assert "swatinem/rust-cache@v2" in linux and pin not in linux
    assert windows.count(pin) == 1 and "swatinem/rust-cache@v2" not in windows
    for name in ("android-worker-apk.yml", "worker-android-trusted-release.yml"):
        body = (workflows / name).read_text(encoding="utf-8")
        assert body.count(pin) == 1 and "swatinem/rust-cache@v2" not in body
    for name in ("worker-android-channels-test2-release.yml", "worker-android-pr197-original-key-012-prerelease.yml", "worker-android-pr197-original-key-prerelease.yml"):
        body = (workflows / name).read_text(encoding="utf-8")
        assert "swatinem/rust-cache@v2" in body and pin not in body
        assert "if: false &&" in body
