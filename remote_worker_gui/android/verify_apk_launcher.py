"""Check that an APK carries the Android launcher layers at each density.

The release variant shortens packaged paths (res/9w.png), so with aapt2 the
layers are looked up in the compiled resource table instead of by path.
"""
import re
import subprocess
import sys
from zipfile import ZipFile


DENSITIES = ("mdpi", "hdpi", "xhdpi", "xxhdpi", "xxxhdpi")
ASSETS = ("ic_launcher", "ic_launcher_foreground", "ic_launcher_round")
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def table_paths(aapt2, apk):
    table = subprocess.check_output([aapt2, "dump", "resources", apk], text=True)
    paths = {}
    for asset in ASSETS:
        block = re.findall(rf"(?m)^ +resource 0x[0-9a-f]+ mipmap/{asset}\n((?: +\([^\n]*\n)+)", table)
        if len(block) == 1:
            for density, path in re.findall(r"\(([a-z]+)(?:-v[0-9]+)?\) \(file\) (\S+)", block[0]):
                paths.setdefault((density, asset), []).append(path)
    return paths


def verify(apk, aapt2=None):
    table = table_paths(aapt2, apk) if aapt2 else None
    with ZipFile(apk) as archive:
        names = archive.namelist()
        for density in DENSITIES:
            for asset in ASSETS:
                path = re.compile(rf"res/mipmap-{density}(?:-v[0-9]+)?/{asset}\.png")
                if table is None:
                    matches = [name for name in names if path.fullmatch(name)]
                else:
                    wanted = table.get((density, asset), [])
                    matches = [name for name in names if name in wanted]
                if len(matches) != 1:
                    raise ValueError(f"Expected one packaged launcher layer: {density}/{asset}")
                with archive.open(matches[0]) as layer:
                    if layer.read(len(PNG_SIGNATURE)) != PNG_SIGNATURE:
                        raise ValueError(f"Invalid PNG launcher layer: {matches[0]}")


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3):
        raise SystemExit("Usage: verify_apk_launcher.py APK [AAPT2]")
    try:
        verify(*sys.argv[1:])
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error)) from error
