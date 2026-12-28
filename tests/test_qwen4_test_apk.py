"""Issue #856: the separate Qwen4 test app, its signing job and the VPS receiver."""
import base64
import datetime as dt
import hashlib
import io
import json
import re
import sys
import zipfile
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import qwen4_test_apk as m  # noqa: E402
import qwen4_test_receiver as r  # noqa: E402

WORKFLOW = ROOT / ".github" / "workflows" / "worker-qwen4-test-apk.yml"
NOW = dt.datetime(2026, 12, 22, tzinfo=dt.timezone.utc)
BASE = "https://apk.example.test/qwen4-test/abc"


def message(data=b"apk", **changes):
    row = {"version": "0.1.10-test.1", "version_code": 2_000_001, "size": len(data),
           "sha256": hashlib.sha256(data).hexdigest(), "notes": "zmiana"} | changes
    return io.BytesIO(json.dumps(row).encode() + b"\n" + data)


def published(root):
    return json.loads((root / "index.json").read_text())["apps"][r.APP]["prerelease"]


def test_receiver_publishes_apk_and_index(tmp_path):
    r.receive(message(), tmp_path, BASE, NOW)
    release = published(tmp_path)
    assert release["files"] == [{"abi": "arm64-v8a", "url": f"{BASE}/worker-qwen4-test-2000001.apk", "size": 3,
                                 "sha256": hashlib.sha256(b"apk").hexdigest()}]
    assert release["package"] == m.PACKAGE and release["signing"]["value"] == m.CERTIFICATE
    assert (tmp_path / "worker-qwen4-test-2000001.apk").read_bytes() == b"apk"


def test_receiver_keeps_three_newest_and_unrelated_files(tmp_path):
    (tmp_path / "other.apk").write_bytes(b"x")
    for code in range(2_000_008, 2_000_013):
        r.receive(message(version_code=code), tmp_path, BASE, NOW)
    assert sorted(path.name for path in tmp_path.glob("*.apk")) == [
        "other.apk", *(f"worker-qwen4-test-{code}.apk" for code in (2_000_010, 2_000_011, 2_000_012))]


@pytest.mark.parametrize("changes, extra", [
    ({"version_code": 2_000_001}, b""),  # same code again
    ({"version_code": 1011}, b""),
    ({"version_code": True}, b""),
    ({"version": "../../x"}, b""),
    ({"size": 4}, b""),  # truncated
    ({}, b"more"),
    ({"sha256": "0" * 64}, b""),
    ({"size": r.MAX_APK + 1}, b""),
    ({"unknown": 1}, b""),
])
def test_refused_upload_keeps_the_previous_build(tmp_path, changes, extra):
    r.receive(message(), tmp_path, BASE, NOW)
    before = {path.name: path.read_bytes() for path in tmp_path.iterdir()}
    stream = message(**({"version_code": 2_000_002} | changes))
    with pytest.raises(r.Refused):
        r.receive(io.BytesIO(stream.getvalue() + extra), tmp_path, BASE, NOW)
    assert {path.name: path.read_bytes() for path in tmp_path.iterdir()} == before


def test_receiver_needs_free_disk_space(tmp_path, monkeypatch):
    monkeypatch.setattr(r.shutil, "disk_usage", lambda _path: type("Usage", (), {"free": r.FREE_RESERVE})())
    with pytest.raises(r.Refused, match="disk"):
        r.receive(message(), tmp_path, BASE, NOW)


def test_configure_sets_a_growing_version_code(tmp_path):
    config = tmp_path / "tauri.conf.json"
    config.write_bytes((ROOT / "remote_worker_gui/src-tauri/tauri.conf.json").read_bytes())
    m.configure(config, 7)
    data = json.loads(config.read_text())
    assert data["bundle"]["android"] == {"versionCode": 2_000_007, "autoIncrementVersionCode": False}
    assert data["identifier"] == m.OFFICIAL_PACKAGE


def test_rename_changes_only_package_and_label(tmp_path):
    strings = tmp_path / "src/main/res/values/strings.xml"
    strings.parent.mkdir(parents=True)
    strings.write_text('<resources>\n    <string name="app_name">A</string>\n'
                       '    <string name="main_activity_title">A</string>\n</resources>\n')
    gradle = tmp_path / "build.gradle.kts"
    source = 'namespace = "pl.marvin.aichessarena.worker"\napplicationId = "pl.marvin.aichessarena.worker"\n'
    gradle.write_text(source)
    m.rename(tmp_path)
    assert gradle.read_text() == source.replace('applicationId = "pl.marvin.aichessarena.worker"',
                                                f'applicationId = "{m.PACKAGE}"')
    assert strings.read_text().count(">Worker Nord test<") == 2
    with pytest.raises(m.TestApkError):
        m.rename(tmp_path)


def test_recolor_changes_only_the_accent_of_the_launcher_icon(tmp_path):
    source = (ROOT / "remote_worker_gui/src-tauri/icons/android-pawn.svg").read_text()
    icon = tmp_path / "icon.svg"
    icon.write_text(source)
    m.recolor(icon)
    assert m.ICON_ACCENT != m.OFFICIAL_ACCENT
    assert icon.read_text() == source.replace(m.OFFICIAL_ACCENT, m.ICON_ACCENT) != source
    with pytest.raises(m.TestApkError):
        m.recolor(icon)


def test_workflow_recolors_the_icon_before_installing_it():
    text = WORKFLOW.read_text()
    assert text.index("qwen4_test_apk.py recolor --icon src-tauri/icons/android-pawn.svg") \
        < text.index("bash android/install_pawn_icons.sh")


PAGE = ROOT / "remote_worker_gui" / "public" / "index.html"


def contrast(a, b):
    def luminance(color):
        parts = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        r_, g, b_ = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in parts]
        return 0.2126 * r_ + 0.7152 * g + 0.0722 * b_
    low, high = sorted((luminance(a), luminance(b)))
    return (high + 0.05) / (low + 0.05)


def test_recolor_page_turns_every_accent_orange(tmp_path):
    source = PAGE.read_text(encoding="utf-8")
    page = tmp_path / "index.html"
    page.write_text(source, encoding="utf-8")
    m.recolor_page(page)
    themed = page.read_text(encoding="utf-8")
    for old, new in m.PAGE_COLORS:
        assert old not in themed and themed.count(new) == 1
    assert themed.count(f'fill="{m.ICON_ACCENT}"') == source.count(f'fill="{m.OFFICIAL_ACCENT}"') > 0
    assert m.OFFICIAL_ACCENT not in themed
    with pytest.raises(m.TestApkError):
        m.recolor_page(page)


def test_test_app_gets_extra_accents_and_the_official_page_does_not(tmp_path):
    source = PAGE.read_text(encoding="utf-8")
    page = tmp_path / "index.html"
    page.write_text(source, encoding="utf-8")
    m.recolor_page(page)
    themed = page.read_text(encoding="utf-8")
    assert m.PAGE_ACCENTS not in source
    # Last in the sheet, so equally specific rules of the page do not win.
    assert themed.count(m.PAGE_ACCENTS + "</style>") == 1
    # Only known tokens, apart from the icon color and the text on it.
    assert set(re.findall(r"#[0-9a-f]{3,8}\b", m.PAGE_ACCENTS)) == {m.ICON_ACCENT, m.ICON_TEXT}
    assert contrast(m.ICON_ACCENT, m.ICON_TEXT) >= 4.5
    assert set(re.findall(r"var\((--[\w-]+)\)", m.PAGE_ACCENTS)) <= set(re.findall(r"(--[\w-]+):", themed))


def test_orange_theme_stays_readable_in_both_modes():
    dark, light = [dict(part.split(":") for part in new.rstrip(";").split(";")) for _, new in m.PAGE_COLORS]
    for theme, surfaces in ((dark, ("#0b1117", "#121b24", "#16212c")), (light, ("#f3f5f7", "#ffffff", "#f6f8fa"))):
        assert contrast(theme["--ac"], theme["--acx"]) >= 4.5
        assert contrast(theme["--ac-fg"], theme["--ac-bg"]) >= 4.5
        for surface in surfaces:
            assert contrast(theme["--ac"], surface) >= 4.5
            assert contrast(theme["--ac-fg"], surface) >= 4.5


def test_workflow_recolors_the_page_before_the_build():
    text = WORKFLOW.read_text()
    assert text.index("--page public/index.html") < text.index("tauri android build")


def bundle(**changes):
    row = {"keystore_b64": base64.b64encode(b"keystore").decode(), "store_password": "pw-secret",
           "ssh_key": "KEY", "ssh_known_hosts": "host key", "ssh_target": "upload@example.test",
           "index_url": f"{BASE}/index.json"} | changes
    return base64.b64encode(json.dumps(row).encode()).decode()


@pytest.fixture
def tools(tmp_path, monkeypatch):
    """Stand-ins for Android build tools and ssh; ssh runs the real receiver."""
    tools, root = tmp_path / "tools", tmp_path / "root"
    tools.mkdir()
    root.mkdir()
    scripts = {
        "aapt": f"echo \"package: name='{m.PACKAGE}' versionCode='2000005' versionName='0.1.10' x\"\n"
                "echo \"native-code: 'arm64-v8a'\"",
        "zipalign": 'if [ "$1" != -c ]; then cp "$4" "$5"; fi',
        "apksigner": 'if [ "$1" = sign ]; then test "$STORE_PASSWORD" = pw-secret; while [ "$1" != --out ]; do shift; done; '
                     f'cp "$3" "$2"; else echo "V3.0 Signer: certificate SHA-256 digest: {m.CERTIFICATE}"; fi',
        "ssh": f'exec "{sys.executable}" -I "{ROOT / "scripts/qwen4_test_receiver.py"}" --root "{root}" --base-url "{BASE}"',
    }
    for name, body in scripts.items():
        (tools / name).write_text(f"#!/bin/sh\nset -e\n{body}\n")
        (tools / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}:/usr/bin:/bin")
    apk = tmp_path / "unsigned.apk"
    with zipfile.ZipFile(apk, "w") as archive:
        archive.writestr("classes.dex", b"x" * 2048)
    return tools, root, apk


def publish(tools, apk, monkeypatch, secret, run="5"):
    monkeypatch.setenv("QWEN4_TEST_BUNDLE", secret)
    monkeypatch.setenv("NOTES", "Nowy przycisk")
    return m.main(["publish", "--tools", str(tools), "--apk", str(apk), "--run-number", run])


def test_publish_end_to_end(tools, monkeypatch, capfd):
    tools, root, apk = tools
    assert publish(tools, apk, monkeypatch, bundle()) == 0
    release = published(root)
    assert (release["version"], release["version_code"], release["notes"]) == ("0.1.10-test.5", 2_000_005, "Nowy przycisk")
    with zipfile.ZipFile(root / "worker-qwen4-test-2000005.apk") as archive:
        assert json.loads(archive.read(m.INDEX_ASSET)) == {"index_url": f"{BASE}/index.json"}
    # Publishing the same build again is refused, with the reason and without the address.
    assert publish(tools, apk, monkeypatch, bundle()) == 1
    log = "".join(capfd.readouterr())
    assert "version code is not newer" in log
    assert "example.test" not in log and "pw-secret" not in log


@pytest.mark.parametrize("secret", ["", "nie-base64", bundle(index_url="http://example.test/a/index.json"),
                                    bundle(ssh_target="-oProxyCommand=x"), bundle(extra="x")])
def test_invalid_secret_publishes_nothing(tools, monkeypatch, secret):
    tools, root, apk = tools
    assert publish(tools, apk, monkeypatch, secret) == 1
    assert not list(root.iterdir())


def test_other_version_code_or_certificate_is_refused(tools, monkeypatch):
    tools, root, apk = tools
    assert publish(tools, apk, monkeypatch, bundle(), run="6") == 1
    monkeypatch.setattr(m, "CERTIFICATE", "0" * 64)
    assert publish(tools, apk, monkeypatch, bundle()) == 1
    assert not list(root.iterdir())


def test_workflow_keeps_the_secret_out_of_the_build():
    text = WORKFLOW.read_text(encoding="utf-8")
    flow = yaml.safe_load(text)
    assert list(flow[True]) == ["workflow_dispatch"]
    assert flow[True]["workflow_dispatch"]["inputs"]["publish"]["default"] is False
    build, publish = flow["jobs"]["build"], flow["jobs"]["publish"]
    for job in (build, publish):
        assert "github.ref == 'refs/heads/main'" in job["if"] and job["permissions"] == {"contents": "read"}
    assert "inputs.publish" in publish["if"] and publish["environment"] == "qwen4-test-apk"
    assert text.count("secrets.") == 1 and "secrets." not in json.dumps(build)
    # The signing job must run scripts from main, not from the built commit.
    checkout = next(step for step in publish["steps"] if "checkout" in step.get("uses", ""))
    assert "ref" not in checkout["with"]
    assert "source_sha" not in json.dumps(publish)
    assert "contents: write" not in text and "gh release" not in text and "actions/cache/save" not in text
    # Inputs reach the shell only through the environment.
    assert not any("${{" in step.get("run", "") for job in (build, publish) for step in job["steps"])


def test_private_address_is_not_in_the_repository_files():
    for path in (WORKFLOW, ROOT / "scripts/qwen4_test_apk.py", ROOT / "scripts/qwen4_test_receiver.py"):
        assert "sslip.io" not in path.read_text(encoding="utf-8")
