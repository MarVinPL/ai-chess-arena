"""Issue #724 stage 2b: offline verification of signed Windows updates and latest.json."""
import base64
import datetime as dt
import hashlib
import json
import os
import sys
from pathlib import Path

import pytest

pytest.importorskip("cryptography")
from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import windows_updater_manifest as m  # noqa: E402

FIXTURES = ROOT / "remote_worker_gui" / "src-tauri" / "tests" / "fixtures"
FIXTURE_PUB = (FIXTURES / "updater-test.pub.b64").read_text().strip()
FIXTURE_SIG = (FIXTURES / "updater-test.sig.b64").read_text().strip()
FIXTURE_DATA = b"issue-724 updater fixture\n"


def make_key():
    # Ephemeral in-memory test key; never written to disk.
    sk = Ed25519PrivateKey.generate()
    pk = sk.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    key_id = os.urandom(8)
    pub = f"untrusted comment: minisign public key: {key_id[::-1].hex().upper()}\n" + \
        base64.b64encode(b"Ed" + key_id + pk).decode() + "\n"
    return sk, key_id, base64.b64encode(pub.encode()).decode()


def sign(sk, key_id, data, version, algo=b"ED"):
    payload = hashlib.blake2b(data, digest_size=64).digest() if algo == b"ED" else data
    sig = sk.sign(payload)
    trusted = f"timestamp:1766160000\tfile:setup.exe\tversion:{version}"
    body = "untrusted comment: signature from tauri secret key\n" + \
        base64.b64encode(algo + key_id + sig).decode() + "\ntrusted comment: " + trusted + "\n" + \
        base64.b64encode(sk.sign(sig + trusted.encode())).decode() + "\n"
    return base64.b64encode(body.encode()).decode()


def test_fixture_signature_verifies_and_binds_version():
    trusted = m.verify_signature(FIXTURE_PUB, FIXTURE_SIG, FIXTURE_DATA, "0.1.6")
    assert "version:0.1.6" in trusted
    with pytest.raises(m.UpdaterError, match="verification failed"):
        m.verify_signature(FIXTURE_PUB, FIXTURE_SIG, b"tampered\n", "0.1.6")
    with pytest.raises(m.UpdaterError, match="signed version"):
        m.verify_signature(FIXTURE_PUB, FIXTURE_SIG, FIXTURE_DATA, "0.1.7")


def test_other_key_legacy_and_malformed_signatures_are_refused():
    sk, key_id, pub = make_key()
    with pytest.raises(m.UpdaterError, match="key id"):
        m.verify_signature(pub, FIXTURE_SIG, FIXTURE_DATA, "0.1.6")
    legacy = sign(sk, key_id, FIXTURE_DATA, "0.1.6", algo=b"Ed")
    with pytest.raises(m.UpdaterError, match="prehashed"):
        m.verify_signature(pub, legacy, FIXTURE_DATA, "0.1.6")
    for bad in ("", "!!!", base64.b64encode(b"garbage").decode(), FIXTURE_PUB):
        with pytest.raises(m.UpdaterError):
            m.verify_signature(pub, bad, FIXTURE_DATA, "0.1.6")
    # Same key id but forged global signature over a changed trusted comment.
    good = base64.b64decode(sign(sk, key_id, FIXTURE_DATA, "0.1.6")).decode().splitlines()
    good[2] = good[2].replace("version:0.1.6", "version:0.1.7")
    forged = base64.b64encode(("\n".join(good) + "\n").encode()).decode()
    with pytest.raises(m.UpdaterError, match="verification failed"):
        m.verify_signature(pub, forged, FIXTURE_DATA, "0.1.7")


def test_manifest_shape_matches_rust_policy():
    when = dt.datetime(2026, 12, 19, 16, 0, tzinfo=dt.timezone.utc)
    manifest = m.build_manifest("0.1.6", FIXTURE_SIG, " Poprawki ", when)
    assert manifest == {
        "version": "0.1.6", "notes": "Poprawki", "pub_date": "2026-12-19T16:00:00Z",
        "platforms": {"windows-x86_64": {
            "signature": FIXTURE_SIG,
            "url": "https://github.com/MarVinPL/ai-chess-arena/releases/download/worker-windows-v0.1.6/AI.Chess.Arena.Worker_0.1.6_x64-setup.exe",
        }},
    }
    policy = (ROOT / "remote_worker_gui/src-tauri/src/desktop_update_policy.rs").read_text(encoding="utf-8")
    assert m.ENDPOINT.split("/download/")[1] in policy.replace("\n    ", "")
    assert 'format!("AI.Chess.Arena.Worker_{version}_x64-setup.exe")' in policy
    for bad_version in ("0.1.6-rc.1", "v0.1.6", "01.1.6", "0.1"):
        with pytest.raises(m.UpdaterError):
            m.build_manifest(bad_version, FIXTURE_SIG, "", when)
    with pytest.raises(m.UpdaterError):
        m.build_manifest("0.1.6", FIXTURE_SIG, "a\x1b[2J", when)


def _conf(tmp_path, pubkey, version="0.1.6"):
    conf = json.loads((ROOT / "remote_worker_gui/src-tauri/tauri.conf.json").read_text(encoding="utf-8"))
    conf["version"] = version
    conf["plugins"]["updater"]["pubkey"] = pubkey
    path = tmp_path / "tauri.conf.json"
    path.write_text(json.dumps(conf), encoding="utf-8")
    return path


def test_repository_config_carries_owner_public_key(capsys):
    conf = ROOT / "remote_worker_gui/src-tauri/tauri.conf.json"
    assert m.main(["check-config", "--conf", str(conf)]) == 0
    assert "UPDATER_CONFIG_OK" in capsys.readouterr().out


def test_empty_public_key_is_refused(tmp_path, capsys):
    assert m.main(["check-config", "--conf", str(_conf(tmp_path, ""))]) == 1
    assert "pubkey is empty" in capsys.readouterr().err


def test_cli_verifies_installer_and_writes_manifest(tmp_path, capsys):
    sk, key_id, pub = make_key()
    conf = _conf(tmp_path, pub)
    assert m.main(["check-config", "--conf", str(conf)]) == 0
    setup = tmp_path / "AI Chess Arena Worker_0.1.6_x64-setup.exe"
    setup.write_bytes(b"MZ fake installer bytes")
    sig = tmp_path / (setup.name + ".sig")
    sig.write_text(sign(sk, key_id, setup.read_bytes(), "0.1.6"), encoding="ascii")
    out = tmp_path / "latest.json"
    args = ["verify-and-build", "--conf", str(conf), "--setup", str(setup), "--sig", str(sig), "--out", str(out)]
    assert m.main(args + ["--notes", "Test"]) == 0
    manifest = json.loads(out.read_text(encoding="utf-8"))
    assert manifest["version"] == "0.1.6" and manifest["notes"] == "Test"
    assert manifest["platforms"]["windows-x86_64"]["signature"] == sig.read_text().strip()
    out.unlink()
    setup.write_bytes(b"MZ tampered")
    assert m.main(args) == 1 and not out.exists()
    assert "verification failed" in capsys.readouterr().err


def test_nord_version_is_next_patch_and_shows_base_with_test_number():
    assert m.channel_version("0.1.16", "nord", 16) == "0.1.17-test.16"
    assert m.channel_version("0.1.16", "latest", 16) == "0.1.16"
    assert m.display_version("0.1.17-test.16") == "0.1.16.2000016"
    assert m.display_version("0.1.16") == "0.1.16"
    m.require_version_for("0.1.16", "nord", "0.1.17-test.16")
    for channel, version in [("latest", "0.1.17-test.16"), ("nord", "0.1.16"), ("nord", "0.1.16-test.1"),
                             ("nord", "0.1.18-test.1"), ("nord", "0.1.17-rc.1"), ("other", "0.1.16")]:
        with pytest.raises(m.UpdaterError):
            m.require_version_for("0.1.16", channel, version)
    manifest = m.build_manifest("0.1.17-test.16", "c2ln", "", dt.datetime.now(dt.timezone.utc))
    assert manifest["platforms"]["windows-x86_64"]["url"].endswith(
        "/worker-windows-v0.1.17-test.16/AI.Chess.Arena.Worker_0.1.17-test.16_x64-setup.exe")
