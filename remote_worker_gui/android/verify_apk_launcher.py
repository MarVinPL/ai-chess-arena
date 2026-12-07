"""Check that an APK carries the Android launcher layers at each density."""
import re
import sys
from zipfile import ZipFile


DENSITIES = ("mdpi", "hdpi", "xhdpi", "xxhdpi", "xxxhdpi")
ASSETS = ("ic_launcher", "ic_launcher_foreground", "ic_launcher_round")
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def verify(apk):
    with ZipFile(apk) as archive:
        names = archive.namelist()
        for density in DENSITIES:
            for asset in ASSETS:
                path = re.compile(rf"res/mipmap-{density}(?:-v[0-9]+)?/{asset}\.png")
                matches = [name for name in names if path.fullmatch(name)]
                if len(matches) != 1:
                    raise ValueError(f"Expected one packaged launcher layer: {density}/{asset}")
                with archive.open(matches[0]) as layer:
                    if layer.read(len(PNG_SIGNATURE)) != PNG_SIGNATURE:
                        raise ValueError(f"Invalid PNG launcher layer: {matches[0]}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: verify_apk_launcher.py APK")
    try:
        verify(sys.argv[1])
    except (OSError, ValueError) as error:
        raise SystemExit(str(error)) from error
