"""Report what the Worker APK is made of, without running or extracting it.

    python3 -I scripts/report_apk_size.py app.apk [--baseline old.apk]
        [--json report.json] [--summary "$GITHUB_STEP_SUMMARY"] [--require-stripped]

Bytes taken in the APK (compressed) add up exactly to the file size: whatever
is not entry data (headers, alignment, signing block) is one separate row.
It sets no size limit (#380); --require-stripped only refuses native libraries
that still carry debug data, which once made them four times larger. APK size is not RAM use, and
GGUF models are downloaded separately and never part of these numbers.
"""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import zipfile

SCHEMA = "arena-apk-size-v1"
NATIVE = {
    "libarena_worker_lib.so": "Aplikacja (Rust/Tauri)",
    "libllama.so": "Silnik llama.cpp",
    "libarena_llama_bridge.so": "Silnik llama.cpp",
    "libnord_engine.so": "Silnik nord",
    "libc++_shared.so": "Biblioteka C++",
}
OVERHEAD = "Nagłówki ZIP, wyrównanie i podpis"
ENTRY_LIMIT = 536870912


def group(name):
    if name.startswith("lib/"):
        library = name.rsplit("/", 1)[-1]
        if library.startswith("libggml"):
            return "Silnik llama.cpp"
        return NATIVE.get(library, "Inne biblioteki natywne")
    if name.endswith(".dex"):
        return "Kod Java/Kotlin (DEX)"
    if name.startswith("res/") or name in ("resources.arsc", "AndroidManifest.xml"):
        return "Zasoby Androida"
    if name.startswith("assets/"):
        return "Assets"
    return "Pozostałe"


def debug_bytes(data):
    """Bytes of sections that strip would remove; None when not readable."""
    if len(data) < 64 or data[:6] != b"\x7fELF\x02\x01":
        return None
    offset, = struct.unpack_from("<Q", data, 40)
    size, count, names = struct.unpack_from("<HHH", data, 58)
    if count == 0:
        return 0
    if size != 64 or names >= count or offset + size * count > len(data):
        return None
    sections = [struct.unpack_from("<IIQQQQ", data, offset + i * size) for i in range(count)]
    start, length = sections[names][4:6]
    table = data[start:start + length]
    total = 0
    for name, kind, _, _, _, length in sections:
        label = table[name:].split(b"\0", 1)[0]
        # NOBITS (8) occupies no file space.
        if kind != 8 and (label in (b".symtab", b".strtab") or
                          label.startswith((b".debug_", b".zdebug_"))):
            total += length
    return total


def measure(path):
    path = Path(path)
    groups, libraries, seen = {}, {}, {}
    with zipfile.ZipFile(path) as apk:
        for info in apk.infolist():
            if info.is_dir():
                continue
            if info.file_size > ENTRY_LIMIT:
                raise ValueError(f"entry too large: {info.filename}")
            row = groups.setdefault(group(info.filename), {"apk": 0, "unpacked": 0, "files": 0})
            row["apk"] += info.compress_size
            row["unpacked"] += info.file_size
            row["files"] += 1
            data = apk.read(info)
            if data:
                seen.setdefault(hashlib.sha256(data).hexdigest(), []).append(info)
            if info.filename.startswith("lib/"):
                libraries[info.filename] = {
                    "apk": info.compress_size, "unpacked": info.file_size,
                    "debug": debug_bytes(data)}
    size = path.stat().st_size
    groups[OVERHEAD] = {"apk": size - sum(g["apk"] for g in groups.values()),
                        "unpacked": 0, "files": 0}
    with path.open("rb") as handle:
        digest = hashlib.file_digest(handle, "sha256").hexdigest()
    return {
        "schema": SCHEMA, "file": path.name, "sha256": digest, "size": size,
        "abis": sorted({n.split("/")[1] for n in libraries}),
        "groups": groups, "libraries": libraries,
        "duplicates": [{"files": sorted(i.filename for i in same),
                        "wasted": sum(i.compress_size for i in same) - same[0].compress_size}
                       for same in seen.values() if len(same) > 1],
    }


def unstripped(report):
    """Libraries with debug data, or whose sections could not be read."""
    return sorted(name for name, row in report["libraries"].items() if row["debug"] != 0)


def number(value):
    return f"{value / 1e6:.2f}"


def change(new, old):
    return f"{(new - old) / 1e6:+.2f}"


def markdown(report, baseline=None):
    size = report["size"]
    lines = ["## Rozmiar APK Workera", "",
             f"`{report['file']}`: **{number(size)} MB** ({size / 1048576:.2f} MiB, {size} B), "
             f"ABI: {', '.join(report['abis']) or 'brak'}, SHA-256 `{report['sha256']}`"]
    if baseline:
        lines.append(f"\nPorównanie z `{baseline['file']}`: {number(baseline['size'])} MB, "
                     f"zmiana {change(size, baseline['size'])} MB.")

    def table(title, key, column):
        rows, old = report[key], baseline[key] if baseline else {}
        empty = {"apk": 0, "unpacked": 0, "debug": 0}
        names = sorted(set(rows) | set(old),
                       key=lambda n: (-rows.get(n, empty)["apk"], n))
        lines.extend(["", f"| {title} | W APK, MB | Udział | Po rozpakowaniu, MB |"
                      + (" Symbole debug, MB |" if column else "")
                      + (" Zmiana w APK, MB |" if baseline else ""),
                      "|---|---:|---:|---:|" + "---:|" * (bool(column) + bool(baseline))])
        for name in names:
            row = rows.get(name, empty)
            line = (f"| {name} | {number(row['apk'])} | {row['apk'] / size:.1%} "
                    f"| {number(row['unpacked'])} |")
            if column:
                line += f" {'?' if row['debug'] is None else number(row['debug'])} |"
            if baseline:
                line += f" {change(row['apk'], old.get(name, empty)['apk'])} |"
            lines.append(line)

    table("Część", "groups", False)
    table("Biblioteka", "libraries", True)
    lines += ["", "Powtórzone pliki: " + (
        f"{len(report['duplicates'])} grup, {sum(d['wasted'] for d in report['duplicates'])} B"
        if report["duplicates"] else "brak") + ".",
        "1 MB = 1 000 000 B. Biblioteki Android rozpakowuje przy instalacji. "
        "Pomiar nie obejmuje RAM ani modeli GGUF."]
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("apk", type=Path)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--json", type=Path)
    parser.add_argument("--summary", type=Path, help="append the Markdown report to this file")
    parser.add_argument("--require-stripped", action="store_true",
                        help="fail when a native library still carries debug data")
    args = parser.parse_args(argv)
    report = measure(args.apk)
    text = markdown(report, measure(args.baseline) if args.baseline else None)
    print(text, end="")
    if args.json:
        args.json.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if args.summary:
        with args.summary.open("a", encoding="utf-8") as handle:
            handle.write(text)
    if args.require_stripped:
        if not report["libraries"]:
            raise SystemExit("no native libraries in the APK")
        if found := unstripped(report):
            raise SystemExit("native libraries with debug data: " + ", ".join(found))


if __name__ == "__main__":
    main()
