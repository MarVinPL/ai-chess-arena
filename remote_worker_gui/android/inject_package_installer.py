#!/usr/bin/env python3
"""Install the native Android PackageInstaller status receiver after Tauri init.

Tauri regenerates gen/android, so all additions live in versioned sources and
are applied deterministically before compilation. Fail closed on unexpected
manifest layout rather than creating an APK without the receiver.
"""
from pathlib import Path
import shutil
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "android" / "WorkerInstallStatusReceiver.kt"
VAULT_SOURCE = ROOT / "android" / "WorkerCredentialVault.kt"
QUIC_SOURCE = ROOT / "android" / "WorkerQuicTransport.kt"
APK_SOURCE = ROOT / "android" / "WorkerApkDownloads.kt"
PUSH_SOURCE = ROOT / "android" / "WorkerPush.kt"
ALERTS_SOURCE = ROOT / "android" / "WorkerAlerts.kt"
REMINDER_SOURCE = ROOT / "android" / "WorkerUpdateReminder.kt"
GRADLE = ROOT / "src-tauri" / "gen" / "android" / "app" / "build.gradle.kts"
FIREBASE = '    implementation("com.google.firebase:firebase-messaging:26.0.3")\n'
ANDROID = ROOT / "src-tauri" / "gen" / "android" / "app" / "src" / "main"
MANIFEST = ANDROID / "AndroidManifest.xml"
TARGET = ANDROID / "java" / "pl" / "marvin" / "aichessarena" / "worker" / SOURCE.name
VAULT_TARGET = TARGET.parent / VAULT_SOURCE.name
ANDROID_NS = "http://schemas.android.com/apk/res/android"
A = f"{{{ANDROID_NS}}}"
ET.register_namespace("android", ANDROID_NS)

BACKUP_STORES = (
    "worker_machine_credential_v1.xml",
    "worker_update_journals_v1.xml",
    "worker_android_installer_status_v1.xml",
)
BACKUP_RULES = "worker_backup_rules"
EXTRACTION_RULES = "worker_data_extraction_rules"

def configure_backup(app):
    # Disable cloud backup entirely; explicit exclusions also cover OEM device transfer.
    app.set(A + "allowBackup", "false")
    app.set(A + "fullBackupContent", "@xml/" + BACKUP_RULES)
    app.set(A + "dataExtractionRules", "@xml/" + EXTRACTION_RULES)
    xml_dir = ANDROID / "res" / "xml"
    xml_dir.mkdir(parents=True, exist_ok=True)
    legacy = ET.Element("full-backup-content")
    modern = ET.Element("data-extraction-rules")
    for section in (legacy, ET.SubElement(modern, "cloud-backup"),
                    ET.SubElement(modern, "device-transfer")):
        for name in BACKUP_STORES:
            ET.SubElement(section, "exclude", domain="sharedpref", path=name)
    for name, rules in ((BACKUP_RULES, legacy), (EXTRACTION_RULES, modern)):
        path = xml_dir / (name + ".xml")
        ET.ElementTree(rules).write(path, encoding="utf-8", xml_declaration=True)
        if ET.tostring(ET.parse(path).getroot()) != ET.tostring(rules):
            raise RuntimeError("Backup rules verification failed")

def add_push(root, app):
    """Wake-up notifications for panel commands (#934); silent until allowed in the app."""
    content = GRADLE.read_text(encoding="utf-8")
    if FIREBASE not in content:
        if content.count("\ndependencies {\n") != 1 or "firebase" in content:
            raise RuntimeError("Generated Android dependencies layout changed")
        GRADLE.write_text(content.replace("\ndependencies {\n", "\ndependencies {\n" + FIREBASE, 1), encoding="utf-8")
    shutil.copyfile(PUSH_SOURCE, TARGET.parent / PUSH_SOURCE.name)
    shutil.copyfile(ALERTS_SOURCE, TARGET.parent / ALERTS_SOURCE.name)
    shutil.copyfile(REMINDER_SOURCE, TARGET.parent / REMINDER_SOURCE.name)
    permission = "android.permission.POST_NOTIFICATIONS"
    if not any(p.get(A + "name") == permission for p in root.findall("uses-permission")):
        root.insert(0, ET.Element("uses-permission", {A + "name": permission}))
    # No Firebase token exists before the person allows control from the panel.
    flag = "firebase_messaging_auto_init_enabled"
    if not any(m.get(A + "name") == flag for m in app.findall("meta-data")):
        ET.SubElement(app, "meta-data", {A + "name": flag, A + "value": "false"})
    cls = "pl.marvin.aichessarena.worker.WorkerPushService"
    if not any(s.get(A + "name") == cls for s in app.findall("service")):
        service = ET.SubElement(app, "service", {A + "name": cls, A + "exported": "false"})
        ET.SubElement(ET.SubElement(service, "intent-filter"), "action",
                      {A + "name": "com.google.firebase.MESSAGING_EVENT"})

def install():
    if not MANIFEST.is_file() or not SOURCE.is_file() or not VAULT_SOURCE.is_file() or not QUIC_SOURCE.is_file() or not APK_SOURCE.is_file() or not PUSH_SOURCE.is_file() or not ALERTS_SOURCE.is_file() or not REMINDER_SOURCE.is_file() or not GRADLE.is_file():
        raise RuntimeError("Android Tauri init or installer source is missing")
    tree = ET.parse(MANIFEST)
    root = tree.getroot()
    if root.tag != "manifest":
        raise RuntimeError("Not an Android manifest")
    app = root.find("application")
    if app is None:
        raise RuntimeError("Android application element missing")
    configure_backup(app)
    cls = "pl.marvin.aichessarena.worker.WorkerInstallStatusReceiver"
    receivers = [r for r in app.findall("receiver") if r.get(A + "name") == cls]
    if len(receivers) > 1:
        raise RuntimeError("Duplicate status receivers")
    if not receivers:
        receiver = ET.SubElement(app, "receiver")
        receiver.set(A + "name", cls)
        receiver.set(A + "exported", "false")
    elif receivers[0].get(A + "exported") != "false":
        raise RuntimeError("Installer receiver must not be exported")
    # HttpEngine (model download) watches the network from its own thread and
    # crashes the whole app without ACCESS_NETWORK_STATE.
    for permission in ("android.permission.REQUEST_INSTALL_PACKAGES",
                       "android.permission.ACCESS_NETWORK_STATE"):
        if not any(p.get(A + "name") == permission for p in root.findall("uses-permission")):
            p = ET.Element("uses-permission")
            p.set(A + "name", permission)
            root.insert(0, p)
    # Test app folder picker (#954); unexported, the official app never starts it.
    probe = "pl.marvin.aichessarena.worker.WorkerFolderProbeActivity"
    if not any(a.get(A + "name") == probe for a in app.findall("activity")):
        ET.SubElement(app, "activity", {A + "name": probe, A + "exported": "false",
                      A + "theme": "@android:style/Theme.Translucent.NoTitleBar"})
    # Opens the app at its updates from the reminder (#1060); it has no window of its own.
    opener = "pl.marvin.aichessarena.worker.WorkerOpenUpdatesActivity"
    if not any(a.get(A + "name") == opener for a in app.findall("activity")):
        ET.SubElement(app, "activity", {A + "name": opener, A + "exported": "false", A + "taskAffinity": "",
                      A + "excludeFromRecents": "true", A + "theme": "@android:style/Theme.NoDisplay"})
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(SOURCE, TARGET)
    shutil.copyfile(VAULT_SOURCE, VAULT_TARGET)
    shutil.copyfile(QUIC_SOURCE, VAULT_TARGET.parent / QUIC_SOURCE.name)
    shutil.copyfile(APK_SOURCE, VAULT_TARGET.parent / APK_SOURCE.name)
    add_push(root, app)
    # The companion is a distinct package/UID. Copy only the client and peer
    # verifier into the Worker, never the observer signer or isolated service.
    supervisor = ROOT / "android" / "stop_supervisor"
    for filename in ("StopPeer.java", "WorkerSupervisorBridge.java"):
        source = supervisor / filename
        if not source.is_file():
            raise RuntimeError("Missing STOP supervisor client source")
        shutil.copyfile(source, TARGET.parent / filename)
    queries = root.find("queries")
    if queries is None:
        queries = ET.Element("queries")
        root.insert(list(root).index(app), queries)
    peer = "pl.arena.stopsupervisor"
    if not any(item.get(A + "name") == peer for item in queries.findall("package")):
        ET.SubElement(queries, "package", {A + "name": peer})
    tree.write(MANIFEST, encoding="unicode", xml_declaration=True)
    # Check the output, not only the in-memory tree.
    output = ET.parse(MANIFEST).getroot()
    if not any(r.get(A + "name") == cls and r.get(A + "exported") == "false"
               for r in output.findall("./application/receiver")):
        raise RuntimeError("Installer receiver was not registered")
    output_app = output.find("application")
    if [s.get(A + "exported") for s in output_app.findall("service")
            if s.get(A + "name") == "pl.marvin.aichessarena.worker.WorkerPushService"] != ["false"]:
        raise RuntimeError("Push service was not registered")
    if any(output_app.get(A + key) != value for key, value in (
        ("allowBackup", "false"),
        ("fullBackupContent", "@xml/" + BACKUP_RULES),
        ("dataExtractionRules", "@xml/" + EXTRACTION_RULES),
    )):
        raise RuntimeError("Backup manifest policy verification failed")
    if not TARGET.is_file():
        raise RuntimeError("Installer receiver source was not copied")
    if not VAULT_TARGET.is_file():
        raise RuntimeError("Android Keystore credential vault source was not copied")
    if not (VAULT_TARGET.parent / QUIC_SOURCE.name).is_file():
        raise RuntimeError("Android QUIC transport source was not copied")
    print("Android Worker receiver, credential vault, QUIC bridge and push service installed")

if __name__ == "__main__":
    install()
