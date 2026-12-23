"""APK size report (#380): totals add up and unstripped libraries are refused."""
import importlib.util
import json
from pathlib import Path
import struct
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("report_apk_size", ROOT / "scripts/report_apk_size.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
LIB = "lib/arm64-v8a/"


def library(**sections):
    """Smallest ELF64 with the given section sizes (`_` in names means `.`)."""
    names, body, rows = b"\0", b"", [(0, 0, 0, 0, 0, 0)]
    for name, size in {**sections, "_shstrtab": None}.items():
        label = len(names)
        names += name.replace("_", ".", 1).encode() + b"\0"
        if size is None:
            data = names
        else:
            data = b"x" * size
        rows.append((label, 8 if name == "_bss" else 1, 0, 0, 64 + len(body), len(data)))
        body += data
    header = struct.pack("<16sHHIQQQIHHHHHH", b"\x7fELF\x02\x01\x01", 3, 183, 1,
                         0, 0, 64 + len(body), 0, 64, 56, 0, 64, len(rows), len(rows) - 1)
    return header + body + b"".join(struct.pack("<IIQQQQIIQQ", *row, 0, 0, 1, 0) for row in rows)


def apk(path, llama):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(LIB + "libarena_worker_lib.so", library(_text=300))
        archive.writestr(LIB + "libllama.so", llama)
        archive.writestr(LIB + "libggml-cpu-android_armv8.0_1.so", library(_text=50))
        archive.writestr(LIB + "libnord_engine.so", library(_text=60))
        archive.writestr("classes.dex", b"d" * 500)
        archive.writestr("resources.arsc", b"r" * 90)
        archive.writestr("res/a.png", b"same")
        archive.writestr("res/b.png", b"same")
    return path


def test_groups_add_up_to_the_file_and_name_the_engine(tmp_path):
    path = apk(tmp_path / "a.apk", library(_text=100))
    report = mod.measure(path)
    assert sum(g["apk"] for g in report["groups"].values()) == path.stat().st_size == report["size"]
    assert report["groups"]["Silnik llama.cpp"]["files"] == 2
    assert report["groups"]["Silnik nord"]["files"] == 1
    assert report["groups"]["Aplikacja (Rust/Tauri)"]["files"] == 1
    assert report["groups"]["Kod Java/Kotlin (DEX)"]["unpacked"] == 500
    assert report["abis"] == ["arm64-v8a"]
    assert [d["files"] for d in report["duplicates"]] == [["res/a.png", "res/b.png"]]


def test_debug_bytes_count_only_what_strip_removes():
    data = library(_text=10, _debug_info=70, _symtab=20, _strtab=5, _dynsym=9, _dynstr=9, _bss=1)
    assert mod.debug_bytes(data) == 95
    assert mod.debug_bytes(library(_text=10)) == 0
    assert mod.debug_bytes(b"not an ELF") is None
    assert mod.debug_bytes(data[:-1]) is None


@pytest.mark.parametrize("llama", [library(_debug_info=70), b"not an ELF"])
def test_unstripped_or_unreadable_library_is_refused_after_the_report(tmp_path, capsys, llama):
    path = apk(tmp_path / "a.apk", llama)
    mod.main([str(path)])
    summary = tmp_path / "summary.md"
    with pytest.raises(SystemExit, match="libllama.so"):
        mod.main([str(path), "--require-stripped", "--summary", str(summary)])
    assert "Rozmiar APK Workera" in summary.read_text(encoding="utf-8")


def test_stripped_apk_passes_and_baseline_shows_the_change(tmp_path, capsys):
    old = apk(tmp_path / "old.apk", library(_text=100, _debug_info=70))
    new = apk(tmp_path / "new.apk", library(_text=100))
    out = tmp_path / "r.json"
    mod.main([str(new), "--baseline", str(old), "--json", str(out), "--require-stripped"])
    text = capsys.readouterr().out
    assert "Porównanie z `old.apk`" in text and "Zmiana w APK, MB" in text
    assert json.loads(out.read_text(encoding="utf-8"))["schema"] == mod.SCHEMA


def test_apk_without_native_libraries_is_refused(tmp_path):
    path = tmp_path / "a.apk"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("classes.dex", b"d")
    with pytest.raises(SystemExit, match="no native libraries"):
        mod.main([str(path), "--require-stripped"])


def test_ci_reports_size_of_the_verified_release_apk():
    build = (ROOT / ".github/workflows/android-worker-apk.yml").read_text(encoding="utf-8")
    step = build.split("- name: Report APK size and require stripped native libraries\n", 1)[1].split("      - name:", 1)[0]
    assert "--require-stripped" in step and "$GITHUB_STEP_SUMMARY" in step
    assert "apk/universal/release/app-universal-release.apk" in step
    assert build.index("Verify signature and SHA-256") < build.index("Report APK size")
