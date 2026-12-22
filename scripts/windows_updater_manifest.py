#!/usr/bin/env python3
"""Issue #724 stage 2b: verify a signed Windows Worker update and write latest.json.

Used only by the trusted, manually dispatched signing workflow. It never sees the
private key: it checks the minisign signature that the Tauri CLI produced against
the PUBLIC key committed in tauri.conf.json, and only then writes the manifest in
exactly the shape that `desktop_update_policy.rs` accepts.
"""
from __future__ import annotations

import argparse
import base64
import binascii
import datetime as dt
import hashlib
import json
import re
import sys
from pathlib import Path

REPO_DOWNLOAD = "https://github.com/MarVinPL/ai-chess-arena/releases/download"
ENDPOINT = f"{REPO_DOWNLOAD}/worker-windows-stable/latest.json"
# Asked only when the first one fails (#949, worker_release_page.py).
FALLBACK_ENDPOINT = "https://arena.148-113-182-137.sslip.io/aktualizacje/windows.json"
# Nord (test) builds are X.Y.Z-test.N, one patch above the official version they are
# built from, and are shown to people as <base>.<2000000 + N>.
TEST_RE = re.compile(r"(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.([1-9][0-9]{0,8})-test\.([1-9][0-9]{0,5})")
TEST_DISPLAY_BASE = 2_000_000
CHANNELS = ("latest", "nord")
VERSION_RE = re.compile(r"(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})")
MAX_NOTES = 8 * 1024


class UpdaterError(ValueError):
    pass


def require(condition: bool, message: str) -> None:
    if not condition:
        raise UpdaterError(message)


def asset_name(version: str) -> str:
    return f"AI.Chess.Arena.Worker_{version}_x64-setup.exe"


def download_url(version: str) -> str:
    return f"{REPO_DOWNLOAD}/worker-windows-v{version}/{asset_name(version)}"


def _b64(text: str, what: str) -> bytes:
    try:
        return base64.b64decode(text.strip(), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise UpdaterError(f"{what}: invalid base64") from exc


def _lines(blob_b64: str, what: str) -> list[str]:
    try:
        return _b64(blob_b64, what).decode("utf-8").splitlines()
    except UnicodeDecodeError as exc:
        raise UpdaterError(f"{what}: not UTF-8") from exc


def channel_version(base: str, channel: str, run_number: int) -> str:
    """Version to build: the official one, or the next patch's test build N."""
    require(channel in CHANNELS, "unknown channel")
    require(VERSION_RE.fullmatch(base) is not None, "tauri.conf.json: version must be stable X.Y.Z")
    if channel == "latest":
        return base
    require(0 < run_number < 1_000_000, "invalid run number")
    major, minor, patch = base.split(".")
    return f"{major}.{minor}.{int(patch) + 1}-test.{run_number}"


def display_version(version: str) -> str:
    match = TEST_RE.fullmatch(version)
    if match is None:
        return version
    major, minor, patch, number = (int(part) for part in match.groups())
    return f"{major}.{minor}.{patch - 1}.{TEST_DISPLAY_BASE + number}"


def require_version_for(base: str, channel: str, version: str) -> None:
    if channel == "latest":
        require(version == base, "Latest channel publishes only the tauri.conf.json version")
        return
    match = TEST_RE.fullmatch(version)
    require(match is not None, "Nord channel publishes only X.Y.Z-test.N")
    require(version == channel_version(base, "nord", int(match[4])), "test version must be one patch above the base")


def parse_public_key(pubkey_b64: str) -> tuple[bytes, bytes]:
    lines = _lines(pubkey_b64, "public key")
    require(len(lines) >= 2 and lines[0].startswith("untrusted comment:"), "public key: bad format")
    raw = _b64(lines[1], "public key")
    require(len(raw) == 42 and raw[:2] == b"Ed", "public key: not an Ed25519 minisign key")
    return raw[2:10], raw[10:]


def verify_signature(pubkey_b64: str, signature_b64: str, data: bytes, version: str) -> str:
    """Return the trusted comment after a full minisign verification (prehashed only)."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    key_id, key = parse_public_key(pubkey_b64)
    lines = _lines(signature_b64, "signature")
    require(len(lines) >= 4 and lines[0].startswith("untrusted comment:"), "signature: bad format")
    raw = _b64(lines[1], "signature")
    require(len(raw) == 74 and raw[:2] == b"ED", "signature: only prehashed (ED) signatures are accepted")
    require(raw[2:10] == key_id, "signature: key id does not match the configured public key")
    require(lines[2].startswith("trusted comment: "), "signature: missing trusted comment")
    trusted = lines[2][len("trusted comment: "):]
    global_sig = _b64(lines[3], "signature")
    require(len(global_sig) == 64, "signature: bad global signature")
    public = Ed25519PublicKey.from_public_bytes(key)
    try:
        public.verify(raw[10:], hashlib.blake2b(data, digest_size=64).digest())
        public.verify(global_sig, raw[10:] + trusted.encode("utf-8"))
    except InvalidSignature as exc:
        raise UpdaterError("signature: verification failed") from exc
    signed = [field[len("version:"):] for field in trusted.split("\t") if field.startswith("version:")]
    require(signed == [version], "signature: signed version does not match")
    return trusted


def build_manifest(version: str, signature_b64: str, notes: str, pub_date: dt.datetime) -> dict:
    require(VERSION_RE.fullmatch(version) is not None or TEST_RE.fullmatch(version) is not None,
            "version must be X.Y.Z or X.Y.Z-test.N")
    notes = notes.strip()
    require(len(notes) <= MAX_NOTES, "notes too long")
    require(not any(ord(c) < 32 and c not in "\n\r\t" for c in notes), "notes contain control characters")
    require(pub_date.tzinfo is not None, "pub_date must be timezone-aware")
    return {
        "version": version,
        "notes": notes,
        "pub_date": pub_date.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "platforms": {
            "windows-x86_64": {"signature": signature_b64.strip(), "url": download_url(version)},
        },
    }


def configured_updater(conf: dict) -> tuple[str, str]:
    version = conf.get("version", "")
    updater = conf.get("plugins", {}).get("updater", {})
    pubkey = updater.get("pubkey", "")
    require(VERSION_RE.fullmatch(version) is not None, "tauri.conf.json: version must be stable X.Y.Z")
    require(bool(pubkey), "tauri.conf.json: plugins.updater.pubkey is empty (owner has not added the public key)")
    require(updater.get("endpoints") == [ENDPOINT, FALLBACK_ENDPOINT], "tauri.conf.json: unexpected updater endpoint")
    require(updater.get("requireSignedVersion") is True, "tauri.conf.json: requireSignedVersion must be true")
    parse_public_key(pubkey)
    return version, pubkey


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check-config", help="fail unless a reviewed public key is configured")
    check.add_argument("--conf", type=Path, required=True)
    check.add_argument("--channel", choices=CHANNELS, default="latest")
    check.add_argument("--run-number", type=int, default=0)
    build = sub.add_parser("verify-and-build", help="verify the signed installer and write latest.json")
    build.add_argument("--conf", type=Path, required=True)
    build.add_argument("--setup", type=Path, required=True)
    build.add_argument("--sig", type=Path, required=True)
    build.add_argument("--notes", default="")
    build.add_argument("--out", type=Path, required=True)
    build.add_argument("--channel", choices=CHANNELS, default="latest")
    build.add_argument("--version", default="", help="built version (default: tauri.conf.json)")
    args = parser.parse_args(argv)
    try:
        conf = json.loads(args.conf.read_text(encoding="utf-8"))
        base, pubkey = configured_updater(conf)
        if args.command == "check-config":
            version = channel_version(base, args.channel, args.run_number)
            print(f"UPDATER_CONFIG_OK version={version}")
            return 0
        version = args.version or base
        require_version_for(base, args.channel, version)
        require(args.setup.name == f"AI Chess Arena Worker_{version}_x64-setup.exe", "unexpected installer name")
        signature = args.sig.read_text(encoding="ascii").strip()
        verify_signature(pubkey, signature, args.setup.read_bytes(), version)
        manifest = build_manifest(version, signature, args.notes, dt.datetime.now(dt.timezone.utc))
        args.out.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"UPDATER_MANIFEST_OK version={version} url={manifest['platforms']['windows-x86_64']['url']}")
        return 0
    except (UpdaterError, OSError, json.JSONDecodeError) as exc:
        print(f"UPDATER_REFUSED: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
