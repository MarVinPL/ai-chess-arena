"""Fail closed when a compiled APK is a debug variant.

A debuggable APK lets anyone with USB debugging read app-private data, and the
debug variant also permits cleartext HTTP in the WebView.
"""
import re
import subprocess
import sys


def check(manifest):
    app = re.search(r"(?m)^( +)E: application \(.*\n((?:.*\n)*?)\1  E:", manifest)
    if not app:
        raise ValueError("Missing compiled application attributes")
    attrs = app.group(2)
    # aapt prints 0x0 for false and 0xffffffff for true.
    debuggable = re.search(r"android:debuggable\([^)]*\)=(.*)$", attrs, re.M)
    if debuggable and debuggable.group(1) != "(type 0x12)0x0":
        raise ValueError("APK is debuggable")
    if not re.search(r"android:usesCleartextTraffic\([^)]*\)=\(type 0x12\)0x0$", attrs, re.M):
        raise ValueError("usesCleartextTraffic is not false")


def verify(aapt, apk):
    check(subprocess.check_output([aapt, "dump", "xmltree", apk, "AndroidManifest.xml"], text=True))
    print("Compiled APK is a non-debuggable release variant without cleartext HTTP")


if __name__ == "__main__":
    verify(*sys.argv[1:])
