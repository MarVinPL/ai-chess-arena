"""Build the Worker as an Android release variant, never as a debug one.

Tauri regenerates Android Gradle files on each init; patch only the known
generated app module and fail closed when its structure changes.

* The release variant is signed with the runner's throwaway debug keystore, so
  the APK stays verifiable by apksigner. The trusted release workflow replaces
  that signature with the original Worker key in its isolated signing job.
* R8 stays off: Rust finds Worker classes and methods by name through JNI, and
  shrinking them needs its own keep rules and device test.
* Native libraries are stripped. Tauri's debug block fills keepDebugSymbols, but
  `packaging` there is the module-wide setting, so the release variant used to
  carry about 80 MB of debug data (#380). Only .symtab and .debug_* go away;
  dlopen/dlsym and JNI use the dynamic symbols, which strip keeps.
"""
from pathlib import Path

GRADLE = (
    Path(__file__).resolve().parents[1]
    / "src-tauri/gen/android/app/build.gradle.kts"
)
RELEASE = '        getByName("release") {\n            optimization {\n               enable = true\n            }\n'
PATCHED = (
    '        getByName("release") {\n'
    '            signingConfig = signingConfigs.getByName("debug")\n'
    '            isDebuggable = false\n'
    '            optimization {\n               enable = false\n            }\n'
    '            packaging {\n                jniLibs.keepDebugSymbols.clear()\n            }\n'
)


def main() -> None:
    if not GRADLE.is_file():
        raise SystemExit("Generated Android app Gradle file missing")
    content = GRADLE.read_text(encoding="utf-8")
    if content.count('getByName("release") {') != 1:
        raise SystemExit("Generated Android Gradle layout changed")
    if PATCHED in content:
        return
    if content.count(RELEASE) != 1:
        raise SystemExit("Generated Android release build type changed")
    GRADLE.write_text(content.replace(RELEASE, PATCHED, 1), encoding="utf-8")


if __name__ == "__main__":
    main()
