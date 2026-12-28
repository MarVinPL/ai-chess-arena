#!/usr/bin/env python3
"""Issue #856: identity, signing and upload of the separate Qwen4 test app.

`configure`, `recolor` and `rename` run in the build job, which has no secrets.
`publish` runs in the signing job. Its only secret, QWEN4_TEST_BUNDLE, is one
base64 line with JSON: the test keystore, the upload SSH key and the private
address of the test index, which is added to the APK as an asset.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from qwen4_test_receiver import CERTIFICATE, FIRST_CODE, MAX_APK, MAX_NOTES, PACKAGE  # noqa: E402

OFFICIAL_PACKAGE = "pl.marvin.aichessarena.worker"
LABEL = "Worker Nord test"
OFFICIAL_ACCENT = "#3fd0bd"
ICON_ACCENT = "#ff9f43"  # Issue #928: tell the two apps apart on the home screen.
ICON_TEXT = "#2a1400"  # Text on the icon color.
# Issue #939: the accent of the app itself, dark theme first, then light.
PAGE_COLORS = (
    ("--ac:#3fd0bd;--acx:#06201d;--ac-fg:#a9efe5;--ac-bg:#11312f;--ac-ln:#24524d;--ac-strong:#3b8f86;",
     "--ac:#ff9f43;--acx:#2a1400;--ac-fg:#ffd2a6;--ac-bg:#3a2410;--ac-ln:#6b4320;--ac-strong:#b8732f;"),
    ("--ac:#0a776c;--acx:#ffffff;--ac-fg:#065c54;--ac-bg:#e2f4f1;--ac-ln:#a9d9d2;--ac-strong:#3f978d;",
     "--ac:#a24f00;--acx:#ffffff;--ac-fg:#874200;--ac-bg:#fdeee0;--ac-ln:#eec39a;--ac-strong:#c27a36;"),
)
# Issue #1066: more orange in the test app only. Text and thin lines use the tokens above, so both modes stay
# readable; filled areas have the color of the icon in both modes.
# Warnings, errors and the chessboards keep their own colors.
PAGE_ACCENTS = f"""/* Test app only: added by scripts/qwen4_test_apk.py. */
:root{{--test:{ICON_ACCENT};--test-tx:{ICON_TEXT}}}
button{{background:var(--test);color:var(--test-tx)}}
body::before{{background:var(--ac-bg)}}
.top{{padding:16px 18px;border:1px solid var(--ac-strong);border-top:4px solid var(--test);border-radius:18px;background:var(--ac-bg)}}
.top p{{color:var(--tx-2)}}
.top .pill:not([data-state="error"]):not([data-state="ok"]){{border-color:var(--ac-strong)}}
.panel{{border-color:var(--ac-ln);border-top:3px solid var(--test)}}
.panel h2{{padding-bottom:8px;border-bottom:2px solid var(--test)}}
.panel h3,.panel h4{{color:var(--ac-fg)}}
.metric{{border-bottom-color:var(--ac-ln)}}
.secondary{{border-color:var(--ac-strong);color:var(--ac-fg)}}
input[type=text],input[type=password],select{{border-color:var(--ac-strong)}}
.step-label::before,.step-actions::before{{background:var(--test);border-color:var(--test);color:var(--test-tx)}}
summary{{color:var(--ac-fg)}}
progress{{accent-color:var(--ac)!important}}
.worker-tabs{{border-top:2px solid var(--test)}}
.worker-tabs a[aria-current="page"]{{background:var(--test);color:var(--test-tx)}}
"""
INDEX_ASSET = "assets/qwen4-test-index.json"
KEY_ALIAS = "androiddebugkey"
BUNDLE_KEYS = {"keystore_b64", "store_password", "ssh_key", "ssh_known_hosts", "ssh_target", "index_url"}


class TestApkError(ValueError):
    """The test APK cannot be prepared or published."""

    __test__ = False


def require(condition: bool, message: str) -> None:
    if not condition:
        raise TestApkError(message)


def version_code(run_number: int) -> int:
    require(run_number > 0, "invalid run number")
    return FIRST_CODE - 1 + run_number


def configure(config: Path, run_number: int) -> None:
    data = json.loads(config.read_text(encoding="utf-8"))
    require(data["identifier"] == OFFICIAL_PACKAGE, "unexpected application identifier")
    data.setdefault("bundle", {}).setdefault("android", {}).update(
        versionCode=version_code(run_number), autoIncrementVersionCode=False)
    config.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def recolor(icon: Path) -> None:
    """Give the launcher icon source of this checkout the test app's color."""
    text = icon.read_text(encoding="utf-8")
    require(f'<rect x="0" y="0" width="512" height="512" fill="{OFFICIAL_ACCENT}"/>' in text, "unexpected launcher icon")
    icon.write_text(text.replace(OFFICIAL_ACCENT, ICON_ACCENT), encoding="utf-8")


def recolor_page(page: Path) -> None:
    """Give the app's own screen in this checkout the test app's color, logo included."""
    text = page.read_text(encoding="utf-8")
    for official, test in PAGE_COLORS:
        require(text.count(official) == 1, "unexpected page colors")
        text = text.replace(official, test)
    require(f'fill="{OFFICIAL_ACCENT}"' in text, "unexpected page logo")
    require(text.count("</style>") == 1, "unexpected page styles")
    text = text.replace("</style>", PAGE_ACCENTS + "</style>")
    page.write_text(text.replace(f'fill="{OFFICIAL_ACCENT}"', f'fill="{ICON_ACCENT}"'), encoding="utf-8")


def rename(android_app: Path) -> None:
    """Give the generated project the test package and label.

    Only applicationId changes. The namespace, and so the class names used from
    Rust, stay the same as in the official app.
    """
    gradle = android_app / "build.gradle.kts"
    text = gradle.read_text(encoding="utf-8")
    old = f'applicationId = "{OFFICIAL_PACKAGE}"'
    require(text.count(old) == 1, "unexpected applicationId")
    gradle.write_text(text.replace(old, f'applicationId = "{PACKAGE}"'), encoding="utf-8")
    strings = android_app / "src/main/res/values/strings.xml"
    text = strings.read_text(encoding="utf-8")
    for name in ("app_name", "main_activity_title"):
        text, count = re.subn(rf'(<string name="{name}">)[^<]*(</string>)', rf"\g<1>{LABEL}\g<2>", text)
        require(count == 1, f"unexpected string {name}")
    strings.write_text(text, encoding="utf-8")


def run(*command: str | Path, **options) -> str:
    result = subprocess.run([str(part) for part in command], capture_output=True, text=True, check=False, **options)
    # Never echo the output: it can name private paths or the upload target.
    require(result.returncode == 0, f"{Path(command[0]).name} failed ({result.returncode})")
    return result.stdout


def verify_identity(tools: Path, apk: Path, code: int) -> str:
    """Check the package, version code and ABI; return versionName."""
    badging = run(tools / "aapt", "dump", "badging", apk)
    match = re.match(rf"package: name='{re.escape(PACKAGE)}' versionCode='{code}' versionName='([0-9]+(?:\.[0-9]+){{2}})'",
                     badging)
    require(match is not None, "unexpected package or version")
    require("native-code: 'arm64-v8a'" in badging.splitlines(), "unexpected ABI")
    return match[1]


def verify_signed(tools: Path, apk: Path, code: int) -> None:
    run(tools / "zipalign", "-c", "-P", "16", "4", apk)
    certificates = run(tools / "apksigner", "verify", "--print-certs", apk)
    found = set(re.findall(r"^(?:Signer #1|V[123](?:\.[0-9]+)? Signer:) certificate SHA-256 digest: ([0-9a-f]{64})$",
                           certificates, re.M))
    require(found == {CERTIFICATE}, "unexpected signing certificate")
    verify_identity(tools, apk, code)


def read_bundle(text: str) -> dict:
    require(bool(text), "secret QWEN4_TEST_BUNDLE is not set")
    try:
        bundle = json.loads(base64.b64decode(text.strip(), validate=True))
    except ValueError:
        raise TestApkError("secret QWEN4_TEST_BUNDLE is not valid") from None
    require(type(bundle) is dict and bundle.keys() == BUNDLE_KEYS
            and all(type(value) is str and value for value in bundle.values()),
            "secret QWEN4_TEST_BUNDLE has unexpected fields")
    require(re.fullmatch(r"https://[a-z0-9.-]+/[A-Za-z0-9/_-]+/index\.json", bundle["index_url"]) is not None,
            "invalid index address")
    require(re.fullmatch(r"[a-z][a-z0-9-]*@[A-Za-z0-9.-]+", bundle["ssh_target"]) is not None, "invalid upload target")
    return bundle


def private_file(path: Path, data: bytes) -> Path:
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
        out.write(data)
    return path


def sign(tools: Path, source: Path, bundle: dict, work: Path) -> Path:
    unsigned, aligned, signed = work / "input.apk", work / "aligned.apk", work / "signed.apk"
    shutil.copyfile(source, unsigned)
    with zipfile.ZipFile(unsigned, "a", zipfile.ZIP_DEFLATED) as archive:
        require(INDEX_ASSET not in archive.namelist(), "index address already present")
        archive.writestr(INDEX_ASSET, json.dumps({"index_url": bundle["index_url"]}))
    run(tools / "zipalign", "-P", "16", "4", unsigned, aligned)
    keystore = private_file(work / "test.keystore", base64.b64decode(bundle["keystore_b64"], validate=True))
    run(tools / "apksigner", "sign", "--ks", keystore, "--ks-key-alias", KEY_ALIAS,
        "--ks-pass", "env:STORE_PASSWORD", "--key-pass", "env:STORE_PASSWORD",
        "--v4-signing-enabled", "false", "--out", signed, aligned,
        env={**os.environ, "STORE_PASSWORD": bundle["store_password"]})
    return signed


def upload(apk: Path, metadata: dict, bundle: dict, work: Path) -> str:
    key = private_file(work / "upload.key", bundle["ssh_key"].strip().encode() + b"\n")
    hosts = private_file(work / "known_hosts", bundle["ssh_known_hosts"].strip().encode() + b"\n")
    command = ["ssh", "-T", "-F", "/dev/null", "-i", str(key), "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
               "-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={hosts}", "-o", "ConnectTimeout=30",
               "-o", "LogLevel=QUIET", bundle["ssh_target"]]
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        process.stdin.write(json.dumps(metadata).encode() + b"\n")
        with apk.open("rb") as data:
            shutil.copyfileobj(data, process.stdin, 1024 * 1024)
    except BrokenPipeError:
        pass  # The receiver refused early; its reason is read below.
    out, error = process.communicate()
    reason = re.search(rb"^TEST_APK_REFUSED: [A-Za-z0-9 .-]+$", error, re.M)
    require(process.returncode == 0, reason[0].decode() if reason else "upload failed")
    return out.decode().strip()


def publish(tools: Path, source: Path, run_number: int, notes: str, secret: str) -> str:
    code = version_code(run_number)
    require(source.is_file() and not source.is_symlink() and 1024 < source.stat().st_size < MAX_APK, "invalid input APK")
    require(len(notes) <= MAX_NOTES, "notes too long")
    name = verify_identity(tools, source, code)
    bundle = read_bundle(secret)
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        signed = sign(tools, source, bundle, work)
        verify_signed(tools, signed, code)
        with signed.open("rb") as data:
            digest = hashlib.file_digest(data, "sha256").hexdigest()
        metadata = {"version": f"{name}-test.{run_number}", "version_code": code,
                    "size": signed.stat().st_size, "sha256": digest, "notes": notes}
        return f"{upload(signed, metadata, bundle, work)} sha256={digest}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    step = commands.add_parser("configure")
    step.add_argument("--config", type=Path, required=True)
    step.add_argument("--run-number", type=int, required=True)
    step = commands.add_parser("recolor")
    step.add_argument("--icon", type=Path, required=True)
    step.add_argument("--page", type=Path, required=True)
    step = commands.add_parser("rename")
    step.add_argument("--android-app", type=Path, required=True)
    for command in ("verify", "publish"):
        step = commands.add_parser(command)
        step.add_argument("--tools", type=Path, required=True)
        step.add_argument("--apk", type=Path, required=True)
        step.add_argument("--run-number", type=int, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "configure":
            configure(args.config, args.run_number)
        elif args.command == "recolor":
            recolor(args.icon)
            recolor_page(args.page)
        elif args.command == "rename":
            rename(args.android_app)
        elif args.command == "verify":
            print(verify_identity(args.tools, args.apk, version_code(args.run_number)))
        else:
            print(publish(args.tools, args.apk, args.run_number, os.environ.get("NOTES", ""),
                          os.environ.pop("QWEN4_TEST_BUNDLE", "")))
    except (TestApkError, OSError, ValueError, LookupError, zipfile.BadZipFile) as exc:
        print(f"TEST_APK_FAILED: {exc if isinstance(exc, TestApkError) else type(exc).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
