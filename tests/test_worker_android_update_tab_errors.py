"""Aktualizacje tab must show the real cause of a failed check (issue: Android 0.1.8 tab)."""
import json
import re
import subprocess
import shutil
from pathlib import Path

import pytest

UI = (Path(__file__).resolve().parents[1] /
      "remote_worker_gui/public/index.html")
RUST = (Path(__file__).resolve().parents[1] /
        "remote_worker_gui/src-tauri/src/credential_journal.rs")


def test_failed_checks_append_native_error_detail():
    html = UI.read_text(encoding="utf-8")
    assert "'. Spróbuj później.'+workerErrorDetail(error)" in html
    assert "'Nie udało się potwierdzić stanu zadań — aktualizacja wstrzymana.'+workerErrorDetail(error)" in html


def test_uninitialized_journal_points_to_admin_window_and_button():
    html = UI.read_text(encoding="utf-8")
    rust = RUST.read_text(encoding="utf-8")
    marker = re.search(r"const updateJournalsUninitialized='([^']+)'", html).group(1)
    # Must match the exact Rust error, otherwise the hint never shows.
    assert f'const ERROR: &str = "{marker}";' in rust
    assert "„Zezwól na aktualizację teraz”" in html
    assert "„Uzgodnij dzienniki aktualizacji”" in html
    assert 'id="initializeUpdateJournals"' in html


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_error_detail_is_bounded_and_empty_safe():
    html = UI.read_text(encoding="utf-8")
    source = re.search(r"function workerErrorDetail\(error\)\{.*?\n\}", html, re.S).group(0)
    script = source + """
console.log(JSON.stringify([workerErrorDetail(undefined), workerErrorDetail(''),
  workerErrorDetail('Brak zapisanego tokenu'), workerErrorDetail('x'.repeat(500)).length]));"""
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout
    assert json.loads(out) == ["", "", " Powód: Brak zapisanego tokenu", len(" Powód: ") + 200]
