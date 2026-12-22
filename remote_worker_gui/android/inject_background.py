#!/usr/bin/env python3
"""Test app only: background service, its permissions and self-update without a tap.

Runs after inject_package_installer.py on the generated Android project, and
only from build_nord_engine.sh when ARENA_TEST_APP_UPDATES=1.
"""
from pathlib import Path
import shutil
import sys
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "android" / "WorkerBackground.kt"
A = "{http://schemas.android.com/apk/res/android}"
ET.register_namespace("android", "http://schemas.android.com/apk/res/android")
PACKAGE = "pl.marvin.aichessarena.worker"
PERMISSIONS = ("FOREGROUND_SERVICE", "FOREGROUND_SERVICE_SPECIAL_USE", "WAKE_LOCK",
               "UPDATE_PACKAGES_WITHOUT_USER_ACTION",
               "SYSTEM_ALERT_WINDOW")


def add_background(manifest: Path) -> None:
    tree = ET.parse(manifest)
    root = tree.getroot()
    app = root.find("application")
    if app is None:
        raise RuntimeError("Android application element missing")
    for name in PERMISSIONS:
        permission = "android.permission." + name
        if not any(p.get(A + "name") == permission for p in root.findall("uses-permission")):
            root.insert(0, ET.Element("uses-permission", {A + "name": permission}))
    service_name = PACKAGE + ".WorkerBackgroundService"
    if not any(s.get(A + "name") == service_name for s in app.findall("service")):
        service = ET.SubElement(app, "service", {
            A + "name": service_name, A + "exported": "false", A + "foregroundServiceType": "specialUse"})
        ET.SubElement(service, "property", {
            A + "name": "android.app.PROPERTY_SPECIAL_USE_FGS_SUBTYPE",
            A + "value": "Collects commands from the owner's Arena panel while the owner keeps it switched on"})
    receiver_name = PACKAGE + ".WorkerUpdatedReceiver"
    if not any(r.get(A + "name") == receiver_name for r in app.findall("receiver")):
        receiver = ET.SubElement(app, "receiver", {A + "name": receiver_name, A + "exported": "false"})
        ET.SubElement(ET.SubElement(receiver, "intent-filter"), "action",
                      {A + "name": "android.intent.action.MY_PACKAGE_REPLACED"})
    tree.write(manifest, encoding="unicode", xml_declaration=True)


def main() -> int:
    main_dir = Path("src-tauri/gen/android/app/src/main")
    add_background(main_dir / "AndroidManifest.xml")
    shutil.copyfile(SOURCE, main_dir / "java" / "pl" / "marvin" / "aichessarena" / "worker" / SOURCE.name)
    return 0


if __name__ == "__main__":
    sys.exit(main())
