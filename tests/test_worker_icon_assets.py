"""Cross-platform Worker icons. Only stdlib; no build or Pillow dependency."""
from pathlib import Path
import json
import re
import hashlib
import xml.etree.ElementTree as ET
import struct
import zlib

ROOT = Path(__file__).resolve().parents[1]
ICONS = ROOT / "remote_worker_gui" / "src-tauri" / "icons"
PNG = b"\x89PNG\r\n\x1a\n"


def png_size(data: bytes) -> tuple[int, int]:
    assert data.startswith(PNG), "missing PNG signature"
    assert data[12:16] == b"IHDR", "missing PNG header"
    width, height, depth, color, compression, filtering, interlace = struct.unpack_from(
        ">IIBBBBB", data, 16
    )
    assert (depth, color, compression, filtering, interlace) == (8, 6, 0, 0, 0)
    return width, height


def rgba(data: bytes) -> bytes:
    """Decode RGBA PNGs with the five standard lossless PNG row filters."""
    width, height = png_size(data)
    offset = 8
    idat = []
    while offset < len(data):
        length = struct.unpack_from(">I", data, offset)[0]
        tag = data[offset + 4:offset + 8]
        start = offset + 8
        if tag == b"IDAT":
            idat.append(data[start:start + length])
        offset += 12 + length
        if tag == b"IEND":
            break
    raw = zlib.decompress(b"".join(idat))
    stride = width * 4
    assert len(raw) == height * (stride + 1)
    previous = bytearray(stride)
    result = bytearray()
    for y in range(height):
        start = y * (stride + 1)
        mode = raw[start]
        current = bytearray(raw[start + 1:start + 1 + stride])
        assert mode in range(5)
        for x in range(stride):
            left = current[x - 4] if x >= 4 else 0
            up = previous[x]
            upper_left = previous[x - 4] if x >= 4 else 0
            if mode == 1:
                current[x] = (current[x] + left) & 255
            elif mode == 2:
                current[x] = (current[x] + up) & 255
            elif mode == 3:
                current[x] = (current[x] + ((left + up) // 2)) & 255
            elif mode == 4:
                p = left + up - upper_left
                dl, du, dul = abs(p - left), abs(p - up), abs(p - upper_left)
                predictor = left if dl <= du and dl <= dul else up if du <= dul else upper_left
                current[x] = (current[x] + predictor) & 255
        result.extend(current)
        previous = current
    return bytes(result)


# #809: desktop icons are the Arena knight logo (same artwork as the web panel favicon).
# SHA-256 of the decoded 512x512 RGBA master, so an accidental redraw is caught.
KNIGHT_MASTER_RGBA_SHA256 = "1786805ba8f415c014bb19fc57a16c3618600bc2c3c388dee8d8978831046981"
TEAL = bytes((0x3f, 0xd0, 0xbd, 255))
DARK = bytes((0x06, 0x20, 0x1d, 255))


def assert_knight_logo(data, size):
    """Rounded teal square with a dark knight: transparent corner, teal edge, dark base."""
    assert png_size(data) == (size, size)
    pixels = rgba(data)
    px = lambda x, y: pixels[(y * size + x) * 4:(y * size + x) * 4 + 4]
    assert px(0, 0)[3] == 0, "corner must stay transparent (rounded square)"
    assert px(int(size * .1), size // 2) == TEAL
    assert px(size // 2, int(size * .8)) == DARK
    dark = sum(pixels[i:i + 4] == DARK for i in range(0, len(pixels), 4))
    assert dark > size * size // 8


def test_desktop_master_is_the_knight_logo():
    master = (ICONS / "icon.png").read_bytes()
    assert png_size(master) == (512, 512)
    assert hashlib.sha256(rgba(master)).hexdigest() == KNIGHT_MASTER_RGBA_SHA256
    assert_knight_logo(master, 512)


def test_linux_png_sizes_show_the_knight_logo():
    for name, size in (("32x32.png", 32), ("128x128.png", 128), ("128x128@2x.png", 256)):
        assert_knight_logo((ICONS / name).read_bytes(), size)


def test_windows_ico_has_each_required_layer():
    data = (ICONS / "icon.ico").read_bytes()
    assert struct.unpack_from("<HHH", data) == (0, 1, 6)
    sizes = []
    spans = []
    for index in range(6):
        w, h, colors, reserved, planes, bpp, length, offset = struct.unpack_from(
            "<BBBBHHII", data, 6 + index * 16)
        size = w or 256
        assert size == (h or 256)
        assert (colors, reserved, planes, bpp) == (0, 0, 1, 32)
        assert offset >= 102 and length > 0 and offset + length <= len(data)
        if size >= 24:
            assert_knight_logo(data[offset:offset+length], size)
        else:
            assert png_size(data[offset:offset+length]) == (size, size)
        sizes.append(size)
        spans.append((offset, offset + length))
    assert sizes == [32, 16, 24, 48, 64, 256]
    spans.sort()
    assert spans[0][0] == 102 and spans[-1][1] == len(data)
    assert all(a[1] == b[0] for a, b in zip(spans, spans[1:]))


def test_tauri_config_lists_native_icons_without_enabling_bundle_release():
    config = json.loads((ROOT / "remote_worker_gui/src-tauri/tauri.conf.json").read_text())
    assert config["bundle"]["active"] is False
    assert config["bundle"]["icon"] == [
        "icons/32x32.png", "icons/128x128.png", "icons/128x128@2x.png",
        "icons/icon.png", "icons/icon.ico",
    ]


def test_android_icons_generated_after_android_init_and_before_build():
    workflow_root = ROOT / ".github/workflows"
    workflows = [workflow_root / name for name in (
        "android-worker-apk.yml", "worker-android-trusted-release.yml",
    )]
    for path in workflows:
        workflow = path.read_text()
        init = workflow.index("npx tauri android init --ci")
        generate = workflow.index("bash android/install_pawn_icons.sh")
        build = workflow.index("tauri android build --apk")
        verify = workflow.index('python3 android/verify_apk_launcher.py "$apk"')
        assert init < generate < build < verify

    script = (ROOT / "remote_worker_gui/android/install_pawn_icons.sh").read_text()
    assert "npx --no-install tauri icon src-tauri/icons/android-pawn.svg" in script
    assert "resource_dir=src-tauri/gen/android/app/src/main/res" in script
    assert 'cmp "$source_dir/$relative" "$resource_dir/$relative"' in script
    assert (ICONS / "android-pawn.svg").is_file()


def test_platform_filters_rebuild_only_affected_icons():
    workflow = (ROOT / ".github/workflows/worker-multiplatform.yml").read_text()
    assert "'remote_worker_gui/src-tauri/icons/icon.png'" in workflow
    assert "'remote_worker_gui/src-tauri/icons/icon.ico'" in workflow
    assert "'remote_worker_gui/src-tauri/icons/32x32.png'" in workflow
    assert "'remote_worker_gui/src-tauri/icons/128x128.png'" in workflow
    assert "'remote_worker_gui/src-tauri/icons/128x128@2x.png'" in workflow
    assert workflow.count("  workflow_dispatch:") == 1
    assert "expected_source_sha:" in workflow
    assert "scripts/android_manual_ci_guard.sh" in workflow


KNIGHT_PATH = ("M17 55h31v-6h-3c0-10-1-18-5-25-2-5-1-10 2-14-6 0-11 2-14 6l-3-5-2 7c-4 3-7 8-8 14"
               "-1 3 1 5 4 5 3 0 4-2 7-3 2-1 5-1 6-3 1 4-3 8-6 12-3 4-5 7-5 9h-4z")


def test_android_launcher_uses_the_arena_knight_without_external_assets():
    """#809: Android launcher = Arena knight logo, full-bleed teal for adaptive masks.

    The file keeps its historical name android-pawn.svg so the release workflows,
    CI path filters and install_pawn_icons.sh stay untouched.
    """
    svg_path = ICONS / "android-pawn.svg"
    svg = svg_path.read_text(encoding="utf-8")
    root = ET.fromstring(svg)
    ns = "{http://www.w3.org/2000/svg}"
    assert root.tag == ns + "svg"
    assert root.get("viewBox") == "0 0 512 512"
    assert (root.get("width"), root.get("height")) == ("512", "512")
    assert [child.tag for child in root] == [ns+"title", ns+"desc", ns+"rect", ns+"g"]
    rect = root.find(ns+"rect")
    assert tuple(rect.get(k) for k in ("x", "y", "width", "height", "fill")) == (
        "0", "0", "512", "512", "#3fd0bd")
    group = root.find(ns+"g")
    path = group.find(ns+"path")
    assert path.get("fill") == "#06201d" and path.get("d") == KNIGHT_PATH
    # Same artwork as the web panel favicon (#809).
    assert f'd="{KNIGHT_PATH}"' in (ROOT / "web/icons/favicon.svg").read_text(encoding="utf-8")
    # Knight (64-unit artwork, ~39x45 units) scaled to stay inside the adaptive-icon safe zone.
    scale = float(re.search(r"scale\(([0-9.]+)\)", group.get("transform")).group(1))
    assert 45 * scale <= 512 * 66 / 108
    assert all(not any(k.endswith("href") for k in node.attrib) for node in root.iter())
    assert not any(token in svg for token in ("https://", "@font-face", "<image", "xlink:href", "<text", "<script"))
    assert svg.count("http://") == 1  # The SVG namespace URI only.


def test_packaged_launcher_layers_reject_missing_density(tmp_path):
    import subprocess
    from zipfile import ZipFile

    script = ROOT / 'remote_worker_gui/android/verify_apk_launcher.py'
    apk = tmp_path / 'worker.apk'
    data = (ICONS / '32x32.png').read_bytes()
    layers = [
        f'res/mipmap-{density}-v4/{asset}.png'
        for density in ('mdpi', 'hdpi', 'xhdpi', 'xxhdpi', 'xxxhdpi')
        for asset in ('ic_launcher', 'ic_launcher_foreground', 'ic_launcher_round')
    ]
    with ZipFile(apk, 'w') as archive:
        for layer in layers:
            archive.writestr(layer, data)
    subprocess.run(['python3', str(script), str(apk)], check=True)
    with ZipFile(apk, 'w') as archive:
        for layer in layers[:-1]:
            archive.writestr(layer, data)
    result = subprocess.run(['python3', str(script), str(apk)], capture_output=True, text=True)
    assert result.returncode != 0
    assert 'xxxhdpi/ic_launcher_round' in result.stderr
