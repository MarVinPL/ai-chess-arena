# Worker application icons

Since #809 every Worker icon shows the Arena knight logo, the same artwork as
the web panel favicon (`web/icons/favicon.svg`): a dark knight (#06201d) on the
"Nocna arena" accent (#3fd0bd). Desktop icons are a rounded square with
transparent corners; Android uses a full-bleed teal square, with the knight
inside the adaptive-icon safe zone (central 66 %), because the launcher applies
its own mask. The in-app header (`public/index.html`) draws the same logo as an
inline SVG, so it needs no network request and no glyph font.

The knight is an original vector drawing made for this project (no font glyph,
no third-party artwork). The Android source keeps its historical file name
`android-pawn.svg` (and `android/install_pawn_icons.sh`) so release workflows
and CI path filters stay unchanged. The new launcher icon reaches phones only
with the next Worker APK release.

| File (src-tauri/icons/) | Dimensions | Purpose |
| --- | --- | --- |
| icon.png | 512 × 512 | Shared desktop master |
| 32x32.png | 32 × 32 | Linux |
| 128x128.png | 128 × 128 | Linux |
| 128x128@2x.png | 256 × 256 | Linux HiDPI |
| icon.ico | 32, 16, 24, 48, 64, 256 px | Windows, PNG-backed RGBA layers |
| android-pawn.svg | Vector | Android launcher (knight, historical name) |

Tauri bundle.icon registers the five desktop resources. Bundle.active remains
false. Windows and Linux builds remain paused (Windows reactivation: #381).

Android CI generates the launcher resources after Android project initialization,
using an isolated output directory (android-generated), then copies and
verifies the generated mipmaps before compiling. This does not overwrite the
desktop assets. Signing, token storage and update handling are unchanged.

Selective CI remains as established by #214: desktop-only icon variants do
not trigger Worker builds while desktop jobs are paused; icon.png is shared,
and android-pawn.svg selects Android. Workflow-only and documentation-only
changes do not trigger app builds. Artifact reuse is separate (#223).

Validation: python -m pytest -q tests/test_worker_icon_assets.py
tests/test_worker_platform_icons.py (on one command line). Tests verify the
decoded RGBA digest of the knight master, the logo colours in every size, ICO
directory and payloads, the Android safe zone, bundle config, Android
generation order and platform routing.
Physical Android validation is deferred to #311; desktop builds remain paused.
