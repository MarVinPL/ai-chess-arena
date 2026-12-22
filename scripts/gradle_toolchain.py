"""GradleToolchainV1: prepare the reviewed wrapper, AGP and app SDK declarations.

No Gradle execution or dependency resolution. Stage the official wrapper files
once; prepare/verify operate offline. Unknown or partially changed templates
require a clean regeneration and a new qualification, not a heuristic patch.
"""
import argparse
import hashlib
import json
import os
import re
from pathlib import Path
import stat
import tempfile
import urllib.request

GRADLE = "9.9.4"
AGP = "9.5.3"
AGP_FROM = "9.5.2"
TAURI_CLI = "2.13.1"
DISTRIBUTION_SHA256 = "b2e9488498a2495d12f499d55c9a16fc48b1961ef051d384e13276e333de9f9b"
AGP_JAR_SHA256 = "1fe359f8e9cd9dcd8d54c4f6547e43a24cf3a968064e34755a472c4eb410adcd"
AGP_POM_SHA256 = "dee29ade82bed203dd7f111adf611cf5f4748df1bf7d26738bb4ddc6a017770c"
PIN_BYTES = (
    "# GradleToolchainV1: cache identity and generated wrapper configuration.\n"
    "distributionBase=GRADLE_USER_HOME\n"
    "distributionPath=wrapper/dists\n"
    f"distributionUrl=https\\://services.gradle.org/distributions/gradle-{GRADLE}-bin.zip\n"
    f"distributionSha256Sum={DISTRIBUTION_SHA256}\n"
    "zipStoreBase=GRADLE_USER_HOME\n"
    "zipStorePath=wrapper/dists\n"
).encode()
WRAPPER_FILES = {
    "gradle-wrapper.jar": (
        "gradle/wrapper/gradle-wrapper.jar",
        "621008afc4f5d59357fcf06ffa644dd5aade5e091bdc363742710445f73cdaf8",
    ),
    "gradlew": ("gradlew", "e01b5c97892572c82405c02b96a3382379100e7d825ce7c48883d95c26928750"),
    "gradlew.bat": ("gradlew.bat", "ad2fac6060c5b929bed15d428e09483e52747d0120874346861ad4ec324af64c"),
}
CLI_INTEGRITY = {
    "@tauri-apps/cli": "sha512-vWZwWKQonYVj82KWxLXXfY4v6wao53t+yFaDvwe+widsox7UJ2yJlzM/RKPFRyjNABkg9RTG6m7QprmZuyHk7g==",
    "@tauri-apps/cli-linux-x64-gnu": "sha512-zwjFjOipdz2X6W9H77yCQGPVPrHy7qQheYKzVXXXoQR39IWsSqylgjgIZ+atq/HOoaEMyn5OxnhggHgjB7NgUg==",
}
PROPERTIES = "gradle/wrapper/gradle-wrapper.properties"
AGP_FILES = {
    "build.gradle.kts": (
        "0e49d739fbc1f7cf4a0b39915c89e70536c56753d3422cc9ac18b54a5b963219",
        "40ddf9322a6c48b3e13a42f10795dc37a78e943ffe88d104a6fe104cfbc9edc0",
    ),
    "buildSrc/build.gradle.kts": (
        "7a081b09cebdc9bb945ad54c835cb426947108bde1060028839a3224e0f9c7c5",
        "eaba8314d1f6f11ef2f164828365a35572e3a61bce0fed834126aad12ff9a9e1",
    ),
}
# Kotlin has no JVM 27 target yet. Compile our build logic for Java 17 with both
# compilers instead of letting them fall back to different versions.
BUILD_SRC = "buildSrc/build.gradle.kts"
BUILD_SRC_TARGET = b"""
java {
    sourceCompatibility = JavaVersion.VERSION_17
    targetCompatibility = JavaVersion.VERSION_17
}

kotlin {
    compilerOptions {
        jvmTarget = org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17
    }
}
"""
SOURCE_HASHES = {
    PROPERTIES: "8840ff0cbb53d8dfbc996cc2c724459bd6100b3c85e87fc44e6691b2043cb06a",
    "gradle/wrapper/gradle-wrapper.jar": "497c8c2a7e5031f6aa847f88104aa80a93532ec32ee17bdb8d1d2f67a194a9c7",
    "gradlew": "a5a5c199ba02189ae8c46a334223371a20599d9c298ef65e7540ede4a3f72d59",
    "gradlew.bat": "59328c7a17f673b1a63040bfb380a0c749e5d6df3406f7f18641060314cd9aa1",
}
# Exact pre/post properties for the qualified source transformations.
FLAGS_SHA256 = "02a22057efb36491da460e4ecee89db4961b14c2aa48db9a33108748418a480d"
MIGRATED_FLAGS_SHA256 = "e2ebb80443420e1b25510aa8a6e515c8ab7a80a8aba0052c5f96e31c26bea554"
MIGRATED_ROOT_SHA256 = "a7c3dab3e02cf898e7ad25a321843b25c49794a7a01e71aa2472301956c13648"
MAX_FILE = 2_000_000
APP_GRADLE = "app/build.gradle.kts"
APP_SDK_OLD = b"    compileSdk = 37\n"
APP_SDK_NEW = (
    b"    compileSdk {\n"
    b"        version = release(37) {\n"
    b"            minorApiLevel = 2\n"
    b"        }\n"
    b"    }\n"
    b'    buildToolsVersion = "37.0.0"\n'
)


def app_sdk_state(data):
    """Recognize only the reviewed declarations; keep other transforms intact."""
    require(data.count(b"android {\n") == 1, "unexpected app Android block")
    for line in (b'    namespace = "pl.marvin.aichessarena.worker"',
                 b'        applicationId = "pl.marvin.aichessarena.worker"',
                 b"        targetSdk = 37"):
        require(data.splitlines().count(line) == 1, "unexpected app identity or targetSdk")
    require(len(re.findall(rb"(?m)^\s*minSdk = [0-9]+$", data)) == 1,
            "unexpected app minSdk")
    require(len(re.findall(rb"(?m)^\s*targetSdk\b", data)) == 1 and
            len(re.findall(rb"(?m)^\s*compileSdk\b", data)) == 1,
            "ambiguous SDK declarations")
    build_tools = re.findall(rb"(?m)^\s*buildToolsVersion\b", data)
    if data.count(APP_SDK_OLD) == 1 and not build_tools:
        return False
    require(data.count(APP_SDK_NEW) == 1 and len(build_tools) == 1,
            "unknown or partial app SDK transformation")
    return True


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def safe_path(path):
    path = Path(os.path.abspath(path))
    require(not any(p.is_symlink() for p in (path, *path.parents)), "linked toolchain path")
    return path


def read_regular(path):
    path = safe_path(path)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        info = os.fstat(f.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and
                not info.st_mode & (stat.S_ISUID | stat.S_ISGID | stat.S_ISVTX),
                "unsafe toolchain file")
        require(info.st_size <= MAX_FILE, "oversized toolchain input")
        data = f.read(MAX_FILE + 1)
        require(len(data) == info.st_size, "toolchain file changed during read")
        return data, stat.S_IMODE(info.st_mode)


def pin_bytes(pin):
    data, _ = read_regular(pin)
    require(data == PIN_BYTES, "Gradle cache pin differs from qualified contract")
    return data


def source_identity(worker):
    package = json.loads(read_regular(worker / "package.json")[0])
    lock = json.loads(read_regular(worker / "package-lock.json")[0])
    require(package["devDependencies"]["@tauri-apps/cli"] == TAURI_CLI, "unexpected CLI manifest")
    packages = lock["packages"]
    require(lock["lockfileVersion"] == 3 and
            packages[""]["devDependencies"]["@tauri-apps/cli"] == TAURI_CLI,
            "unexpected CLI lock")
    for name, integrity in CLI_INTEGRITY.items():
        item = packages["node_modules/" + name]
        url = f"https://registry.npmjs.org/{name}/-/{name.split('/')[-1]}-{TAURI_CLI}.tgz"
        require((item.get("version"), item.get("integrity"), item.get("resolved")) ==
                (TAURI_CLI, integrity, url), "unqualified CLI package")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError("unexpected wrapper redirect")


def fetch_wrapper(path, sha256):
    url = f"https://raw.githubusercontent.com/gradle/gradle/v{GRADLE}/{path}"
    request = urllib.request.Request(url, headers={"User-Agent": "Arena-GradleToolchainV1"})
    with urllib.request.build_opener(NoRedirect).open(request, timeout=30) as f:
        data = f.read(MAX_FILE + 1)
    require(len(data) <= MAX_FILE and digest(data) == sha256, "official wrapper checksum mismatch")
    return data


def stage(pin, directory):
    props = pin_bytes(pin)
    directory = safe_path(directory)
    require(directory.parent.is_dir() and not directory.exists(), "staging must be fresh")
    files = {name: fetch_wrapper(path, sha) for name, (path, sha) in WRAPPER_FILES.items()}
    files["gradle-wrapper.properties"] = props
    directory.mkdir(mode=0o700)
    for name, data in files.items():
        with (directory / name).open("xb") as f:
            f.write(data)
        (directory / name).chmod(0o700 if name == "gradlew" else 0o600)


def staged_files(pin, directory):
    props = pin_bytes(pin)
    result = {}
    for name, (path, sha) in WRAPPER_FILES.items():
        data, _ = read_regular(directory / name)
        require(digest(data) == sha, "staged wrapper checksum mismatch")
        result[path] = data
    require(read_regular(directory / "gradle-wrapper.properties")[0] == props, "staged pin mismatch")
    result[PROPERTIES] = props
    return result


def inspect(worker, pin):
    worker = safe_path(worker)
    source_identity(worker)
    props = pin_bytes(pin)
    android = safe_path(worker / "src-tauri/gen/android")
    flags = digest(read_regular(android / "gradle.properties")[0])
    require(flags in (FLAGS_SHA256, MIGRATED_FLAGS_SHA256),
            "unexpected Kotlin/DSL compatibility properties")
    old = dict(SOURCE_HASHES, **{name: pair[0] for name, pair in AGP_FILES.items()})
    new = {path: sha for path, sha in WRAPPER_FILES.values()}
    new[PROPERTIES] = digest(props)
    new.update({name: pair[1] for name, pair in AGP_FILES.items()})
    files = {name: read_regular(android / name) for name in old}
    require(files["gradlew"][1] & stat.S_IXUSR, "non-executable Gradle launcher")
    actual = {name: digest(value[0]) for name, value in files.items()}
    app = read_regular(android / APP_GRADLE)
    app_ready = app_sdk_state(app[0])
    if flags == MIGRATED_FLAGS_SHA256:
        new["build.gradle.kts"] = MIGRATED_ROOT_SHA256
        require(actual == new and app_ready, "partial Kotlin migration")
    require((flags == FLAGS_SHA256 and actual == old and not app_ready) or (actual == new and app_ready),
            "unknown or partially changed Gradle template")
    files[APP_GRADLE] = app
    return android, files, actual == new, new


def replace_file(path, data, mode):
    # All inputs have been validated first; an interrupted multi-file update
    # remains deliberately unqualified until clean regeneration.
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        temporary = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fchmod(f.fileno(), mode)
            os.fsync(f.fileno())
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def prepare(worker, pin, directory):
    android, files, already, expected = inspect(worker, pin)
    target = staged_files(pin, directory)
    if already:
        return
    for name in AGP_FILES:
        previous = files[name][0]
        old = f"com.android.tools.build:gradle:{AGP_FROM}".encode()
        new = f"com.android.tools.build:gradle:{AGP}".encode()
        require(previous.count(old) == 1, "ambiguous AGP declaration")
        target[name] = previous.replace(old, new, 1)
        if name == BUILD_SRC:
            target[name] += BUILD_SRC_TARGET
    require({name: digest(data) for name, data in target.items()} == expected,
            "transformation differs from qualified output")
    target[APP_GRADLE] = files[APP_GRADLE][0].replace(APP_SDK_OLD, APP_SDK_NEW, 1)
    require(app_sdk_state(target[APP_GRADLE]), "unqualified app SDK output")
    for name, data in target.items():
        replace_file(android / name, data, files[name][1])
    verify(worker, pin)


def verify(worker, pin):
    _, _, ready, _ = inspect(worker, pin)
    require(ready, "Gradle toolchain not prepared")


def verify_resolved(gradle_home):
    modules = safe_path(gradle_home / "caches/modules-2/files-2.1")
    root = safe_path(modules / "com.android.tools.build/gradle" / AGP)
    jars = sorted(root.glob(f"*/gradle-{AGP}.jar"))
    require(bool(jars), "missing resolved AGP jar")
    for jar in jars:
        jar = safe_path(jar)
        with os.fdopen(os.open(jar, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
            info = os.fstat(f.fileno())
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and
                    0 < info.st_size <= 100_000_000, "unsafe resolved AGP jar")
            require(hashlib.file_digest(f, "sha256").hexdigest() == AGP_JAR_SHA256,
                    "resolved AGP checksum mismatch")
    # Kotlin DSL's embedded version is not the selected external KGP.
    # Inventory the cache for diagnostics without equating it to resolution.
    kotlin = safe_path(modules / "org.jetbrains.kotlin/kotlin-gradle-plugin")
    versions = sorted(p.name for p in kotlin.iterdir()
                      if p.is_dir() and not p.is_symlink())
    require(bool(versions), "missing Kotlin Gradle plugin cache entries")
    print("RESOLVED_AGP_ARCHIVE_OK=" + AGP)
    print("KGP_CACHE_CANDIDATES=" + json.dumps(versions))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["stage", "prepare", "verify", "verify-resolved", "version"])
    parser.add_argument("--pin", required=True, type=Path)
    parser.add_argument("--worker", type=Path)
    parser.add_argument("--staging", type=Path)
    parser.add_argument("--gradle-home", type=Path)
    args = parser.parse_args()
    try:
        pin_bytes(args.pin)
        if args.command == "version":
            print(GRADLE)
            return
        if args.command == "stage":
            require(args.staging is not None, "missing staging directory")
            stage(args.pin, args.staging)
        elif args.command == "prepare":
            require(args.worker is not None and args.staging is not None, "missing prepare input")
            prepare(args.worker, args.pin, args.staging)
        elif args.command == "verify-resolved":
            require(args.worker is not None and args.gradle_home is not None, "missing resolved input")
            verify(args.worker, args.pin)
            verify_resolved(args.gradle_home)
        else:
            require(args.worker is not None, "missing worker directory")
            verify(args.worker, args.pin)
        print(f"GRADLE_TOOLCHAIN_V1_{args.command.upper()}_OK gradle={GRADLE} agp={AGP}")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f"GradleToolchainV1 refused: {exc}\n")


if __name__ == "__main__":
    main()
