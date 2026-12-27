"""The published Worker APK is an optimized, non-debuggable release variant."""
import importlib.util
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
ANDROID = ROOT / "remote_worker_gui/android"
TRUSTED = (ROOT / ".github/workflows/worker-android-trusted-release.yml").read_text()
COMPILE = (ROOT / ".github/workflows/android-worker-apk.yml").read_text()

GENERATED = '''android {
    buildTypes {
        getByName("debug") {
            isDebuggable = true
        }
        getByName("release") {
            optimization {
               enable = true
            }
            proguardFiles()
        }
    }
}
'''


def load(name):
    spec = importlib.util.spec_from_file_location(name, ANDROID / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_release_build_type_is_signed_not_debuggable_and_unshrunk(tmp_path, monkeypatch):
    module = load("configure_release_build")
    gradle = tmp_path / "build.gradle.kts"
    monkeypatch.setattr(module, "GRADLE", gradle)
    gradle.write_text(GENERATED)
    module.main()
    patched = gradle.read_text()
    release = patched.split('getByName("release") {', 1)[1]
    assert 'signingConfig = signingConfigs.getByName("debug")' in release
    assert "isDebuggable = false" in release
    assert "enable = false" in release and "enable = true" not in release
    # The generated debug block keeps symbols module-wide; release drops that list.
    assert "jniLibs.keepDebugSymbols.clear()" in release
    assert "keepDebugSymbols" not in patched.split('getByName("release") {', 1)[0]
    module.main()
    assert gradle.read_text() == patched


@pytest.mark.parametrize("content", [
    GENERATED.replace("enable = true", "enable = maybe"),
    GENERATED.replace('getByName("release")', 'getByName("other")'),
    GENERATED + GENERATED,
])
def test_unknown_gradle_layout_is_refused_unchanged(tmp_path, monkeypatch, content):
    module = load("configure_release_build")
    gradle = tmp_path / "build.gradle.kts"
    monkeypatch.setattr(module, "GRADLE", gradle)
    gradle.write_text(content)
    with pytest.raises(SystemExit):
        module.main()
    assert gradle.read_text() == content


def manifest(*attributes):
    lines = ["E: manifest (line=2)", "    E: application (line=9)"]
    lines += ["      A: android:" + a for a in attributes]
    return "\n".join(lines + ["      E: activity (line=20)", ""])


CLEAR = "usesCleartextTraffic(0x010104ec)=(type 0x12)"
DEBUG = "debuggable(0x0101000f)=(type 0x12)"


def test_apk_verifier_accepts_release_only():
    check = load("verify_apk_release_variant").check
    check(manifest(CLEAR + "0x0"))
    check(manifest(DEBUG + "0x0", CLEAR + "0x0"))
    for bad in ((DEBUG + "0xffffffff", CLEAR + "0x0"), (CLEAR + "0xffffffff",), ()):
        with pytest.raises(ValueError):
            check(manifest(*bad))


@pytest.mark.parametrize("workflow", [TRUSTED, COMPILE])
def test_workflows_build_and_verify_release_variant(workflow):
    builds = re.findall(r"tauri android build .*", workflow)
    assert builds == ["tauri android build --apk --target aarch64 --ci"]
    assert "app-universal-debug.apk" not in workflow
    assert (workflow.index("android/configure_release_build.py")
            < workflow.index(builds[0])
            < workflow.index("android/verify_apk_release_variant.py"))


def test_trusted_jobs_refuse_debuggable_apk_before_and_after_signing():
    guard = 'if grep -Fq application-debuggable <<< "$badging"; then'
    assert TRUSTED.count(guard) == TRUSTED.count("native-code: 'arm64-v8a'") == 4


def test_launcher_layers_are_found_behind_shortened_release_paths(tmp_path, monkeypatch):
    from zipfile import ZipFile
    module = load("verify_apk_launcher")
    apk = tmp_path / "worker.apk"
    lines, paths = [], []
    for i, asset in enumerate(module.ASSETS):
        lines.append(f"    resource 0x7f0d000{i} mipmap/{asset}")
        for j, density in enumerate(module.DENSITIES):
            paths.append(f"res/{i}{j}.png")
            lines.append(f"      ({density}) (file) {paths[-1]} type=PNG")
    monkeypatch.setattr(module.subprocess, "check_output",
                        lambda command, text: "\n".join(lines) + "\n")
    with ZipFile(apk, "w") as archive:
        for path in paths:
            archive.writestr(path, module.PNG_SIGNATURE)
    module.verify(apk, "aapt2")
    with pytest.raises(ValueError, match="mdpi/ic_launcher"):
        module.verify(apk)
    del lines[1]
    with pytest.raises(ValueError, match="mdpi/ic_launcher"):
        module.verify(apk, "aapt2")


def test_backup_policy_is_read_through_the_resource_table(tmp_path, monkeypatch):
    from zipfile import ZipFile
    module = load("verify_apk_backup")
    apk = tmp_path / "worker.apk"
    with ZipFile(apk, "w") as archive:
        archive.writestr("res/n1.xml", b"x")
        archive.writestr("res/vI.xml", b"x")
    application = manifest(
        "allowBackup(0x01010280)=(type 0x12)0x0",
        "fullBackupContent(0x010104eb)=@0x7f120001",
        "dataExtractionRules(0x0101063e)=@0x7f120002")
    table = "".join(
        f'        resource {ref} pl.x:xml/{name}: t=0x03 d=0x1 (s=0x0008 r=0x00)\n          (string8) "{path}"\n'
        for ref, name, path in (
            ("0x7f120001", "worker_backup_rules", "res/n1.xml"),
            ("0x7f120002", "worker_data_extraction_rules", "res/vI.xml")))

    def rules(*sections, stores=module.STORES):
        out = ""
        for section in sections:
            out += f"  E: {section} (line=1)\n"
            for store in sorted(stores):
                out += ('    E: exclude (line=1)\n'
                        f'      A: domain="sharedpref" (Raw: "sharedpref")\n      A: path="{store}" (Raw: "{store}")\n')
        return out

    dumps = {"AndroidManifest.xml": application,
             "res/n1.xml": rules("full-backup-content"),
             "res/vI.xml": rules("cloud-backup", "device-transfer")}
    monkeypatch.setattr(module.subprocess, "check_output",
                        lambda command, text: table if "resources" in command else dumps[command[-1]])
    module.verify("aapt", apk)
    dumps["res/vI.xml"] = rules("cloud-backup", "device-transfer", stores=set())
    with pytest.raises(ValueError, match="Incomplete exclusions"):
        module.verify("aapt", apk)
