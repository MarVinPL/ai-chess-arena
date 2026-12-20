"""NativeToolchainMigrationV1: pinned hosted Android native toolchain.

Bootstrap is for separately authorized hosted build jobs only. Observations
and archive verification are separate; historical v3/v1 algorithms unchanged.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tarfile
import tempfile
import urllib.request

NDK = "30.0.16248370"
CMAKE = "4.5.2"
NINJA = "1.13.2"
RESERVE = 10_000_000_000
# #640: entry threshold, not an upper bound on the full build's allocations.
NATIVE_BOOTSTRAP_HEADROOM = 6_000_000_000
MANUAL_WORKFLOW_REF = "MarVinPL/ai-chess-arena/.github/workflows/worker-multiplatform.yml@refs/heads/main"
MANUAL_RESOURCE_PHASES = ("before-setup", "before-sdk", "before-native", "after-native",
                          "before-worker", "before-compile", "after-compile", "final")
NDK_SHA1 = "5107f898313790e449e87eee2183d9a20602dee9"
CLANG_REV = "r574158c"
ARCHIVES = {
    "ndk": ("https://dl.google.com/android/repository/android-ndk-r30-linux.zip",
            738633529, "753611f410d002cfcd3f3dc2ef49aad532089d3180b436c060a90bf0fcb64df2"),
    "cmake": ("https://github.com/Kitware/CMake/releases/download/v4.5.2/cmake-4.5.2-linux-x86_64.tar.gz",
              66999551, "0a00a79ae6bf9f829d9b88a9b1a770db7a5d6fc188cc18cdec698916ec9c257a"),
    "ninja": ("https://github.com/ninja-build/ninja/releases/download/v1.13.2/ninja-linux.zip",
              134040, "5749cbc4e668273514150a80e387a957f933c6ed3f5f11e03fb30955e2bbead6"),
}
NDK_INPUTS = {
    "source.properties": "e73b7dc557cea2da9212c09ee1795434957d62e63b7550eef69fd1887a355d94",
    "toolchains/llvm/prebuilt/linux-x86_64/clang_source_info.md": "22a60039318372c44c09b6bbb5aa5acb770a006ed3a2efaa372434e5ba4be0b2",
    "build/cmake/android.toolchain.cmake": "98f1804e1a06e1d20a50933d2ea437fe43017fc6d1e4f6bc2d2838f6bbd44b4c",
    "build/cmake/android-legacy.toolchain.cmake": "be4ed442df676e42f3477b922fe9e13652f54c3aabefa584181cdc065d607b87",
    "build/cmake/flags.cmake": "efbd7098eb9850910094a2b372560705518d6c3203471074cddd4195068299e0",
    "meta/platforms.json": "b6dabac125d7c4a8dec6f48798537c8bb33466516f1679d33d1869d335261a10",
    "meta/system_libs.json": "48de76ef2a7ed0a2b284d8904991a0de741e015c4c08c1a1ce63f64a3d1420e2",
}
LLVM = "toolchains/llvm/prebuilt/linux-x86_64"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def sha(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def contained(root, name):
    root = Path(root).resolve(strict=True)
    file = (root / name).resolve(strict=True)
    require(file.is_relative_to(root) and file.is_file(), "native tool escapes installation")
    return file


def verify_ndk(ndk):
    for name, digest in NDK_INPUTS.items():
        require(sha(contained(ndk, name)) == digest, "NDK input differs: " + name)
    for api in (24, 31):
        for suffix in ("clang", "clang++"):
            contained(ndk, f"{LLVM}/bin/aarch64-linux-android{api}-{suffix}")
        contained(ndk, f"{LLVM}/sysroot/usr/lib/aarch64-linux-android/{api}/libc.so")


def fetch(name, target):
    url, size, expected = ARCHIVES[name]
    h = hashlib.sha256()
    h1 = hashlib.sha1()
    n = 0
    with urllib.request.urlopen(url, timeout=60) as response, target.open("xb") as f:
        while chunk := response.read(4 * 1024 * 1024):
            n += len(chunk)
            require(n <= size, "archive length exceeded")
            h.update(chunk)
            h1.update(chunk)
            f.write(chunk)
    require(n == size and h.hexdigest() == expected, "archive integrity differs: " + name)
    require(name != "ndk" or h1.hexdigest() == NDK_SHA1, "NDK publisher SHA-1 differs")


def manual_compile_context():
    # The existing guard is the authority. Other dispatch workflows and
    # automatic builds retain the original policy, irrespective of inputs.
    return (os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch" and
            os.environ.get("GITHUB_WORKFLOW_REF") == MANUAL_WORKFLOW_REF)


def authorize_manual_resources():
    require(manual_compile_context(), "manual compile-only context required")
    require(os.environ.get("GITHUB_ACTIONS") == "true" and
            os.environ.get("GITHUB_JOB") == "apk", "manual Android job required")
    root = Path(__file__).resolve().parents[1]
    require(Path(os.environ["GITHUB_WORKSPACE"]).resolve(strict=True) == root,
            "manual checkout differs")
    subprocess.run(["bash", str(root / "scripts/android_manual_ci_guard.sh")],
                   cwd=root, check=True)


def resource_path(raw):
    path = Path(raw)
    require(path.is_absolute(), "resource path must be absolute")
    # Configured cache roots can be absent before setup. Observe the actual
    # existing ancestor, then observe the installed paths at later checkpoints.
    path = path.resolve()
    while True:
        try:
            path.stat()
            require(path.is_dir(), "resource root is not a directory")
            return path
        except FileNotFoundError:
            require(path != path.parent, "resource path unavailable")
            path = path.parent


def resource_mount(path, device):
    output = subprocess.check_output(
        ["findmnt", "--json", "--target", str(path),
         "--output", "TARGET,SOURCE,FSTYPE,MAJ:MIN"], text=True, timeout=10)
    entries = json.loads(output)["filesystems"]
    require(len(entries) == 1, "ambiguous resource mount")
    mount = entries[0]
    require(mount["maj:min"] == f"{os.major(device)}:{os.minor(device)}" and
            all(mount.get(k) for k in ("target", "source", "fstype")),
            "resource mount identity differs")
    return mount


def manual_resources(phase):
    require(phase in MANUAL_RESOURCE_PHASES, "unknown resource phase")
    authorize_manual_resources()
    image = {key: os.environ.get(key, "") for key in ("ImageOS", "ImageVersion")}
    require(all(image.values()), "runner image identity missing")
    roots = {key: os.environ[key] for key in (
        "GITHUB_WORKSPACE", "HOME", "ANDROID_HOME", "RUNNER_TEMP", "RUNNER_TOOL_CACHE")}
    for raw in roots.values():
        require(Path(raw).is_absolute() and Path(raw).is_dir(),
                "required runner resource root unavailable")
    roots["system_temp"] = "/tmp"
    # Observe the real cache roots too, even when the tool uses its default
    # rather than exporting a variable. Missing directories are not created.
    home = Path(roots["HOME"])
    for key, default in (("CARGO_HOME", home / ".cargo"),
                         ("RUSTUP_HOME", home / ".rustup"),
                         ("GRADLE_USER_HOME", home / ".gradle"),
                         ("XDG_CACHE_HOME", home / ".cache"),
                         ("NPM_CONFIG_CACHE", home / ".npm")):
        roots[key] = os.environ.get(key) or str(default)
    for key in ("TMPDIR", "npm_config_cache"):
        if os.environ.get(key):
            roots[key] = os.environ[key]
    pools = {}
    for key, raw in roots.items():
        path = resource_path(raw)
        device = path.stat().st_dev
        v = os.statvfs(path)
        require(v.f_frsize > 0 and 0 < v.f_bavail <= v.f_blocks and
                0 < v.f_favail <= v.f_files and not (v.f_flag & os.ST_RDONLY),
                "insufficient or unknown manual bytes/inodes")
        mount = resource_mount(path, device)
        # Do not sum free bytes of bind mounts or of possibly shared backing
        # storage. The least available observed value controls each device.
        free = v.f_bavail * v.f_frsize
        pool = pools.setdefault(device, {"device": device, "fsid": v.f_fsid,
                                         "free_bytes": free, "free_inodes": v.f_favail,
                                         "paths": []})
        require(pool["fsid"] == v.f_fsid, "resource filesystem identity differs")
        pool["free_bytes"] = min(pool["free_bytes"], free)
        pool["free_inodes"] = min(pool["free_inodes"], v.f_favail)
        pool["paths"].append({"role": key, "path": str(path), "mount": mount})
    if phase == "before-native":
        for pool in pools.values():
            if any(p["role"] in ("ANDROID_HOME", "RUNNER_TEMP") for p in pool["paths"]):
                require(pool["free_bytes"] >= NATIVE_BOOTSTRAP_HEADROOM,
                        "insufficient manual native setup disk headroom")
    # Point observations only: no promised allocation ceiling or authorization
    # of another runner. Errors remain fatal; verification still must succeed.
    print("manual resource observation: " + json.dumps({
        "phase": phase, "image": image, "source": os.environ["GITHUB_SHA"],
        "run": os.environ["GITHUB_RUN_ID"], "attempt": os.environ["GITHUB_RUN_ATTEMPT"],
        "job": os.environ["GITHUB_JOB"], "pools": list(pools.values())
    }, sort_keys=True))


def bootstrap():
    require(os.environ.get("GITHUB_ACTIONS") == "true" and
            os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted" and
            os.environ.get("RUNNER_OS") == "Linux" and os.environ.get("RUNNER_ARCH") == "X64" and
            platform.machine() == "x86_64", "hosted Linux x64 build required")
    sdk = Path(os.environ["ANDROID_HOME"]).resolve(strict=True)
    temp = Path(os.environ["RUNNER_TEMP"]).resolve(strict=True)
    ndk = sdk / "ndk" / NDK
    tools = temp / "arena-native-tools"
    require(not tools.exists() and not tools.is_symlink(),
            "existing native install; refuse overwrite")
    require(not ndk.is_symlink(), "existing native install; refuse overwrite")
    reuse_ndk = ndk.exists()
    if reuse_ndk:
        require(ndk.is_dir(), "existing native install; refuse overwrite")
        verify_ndk(ndk)
    manual = manual_compile_context()
    if manual:
        manual_resources("before-native")
    else:
        # Keep the original policy for automatic CI, warmup and trusted release.
        for path in (sdk, temp):
            require(shutil.disk_usage(path).free >= RESERVE + NATIVE_BOOTSTRAP_HEADROOM,
                    "insufficient native setup disk headroom")
    (sdk / "ndk").mkdir(exist_ok=True)
    require(not (sdk / "ndk").is_symlink(), "linked NDK parent")
    with tempfile.TemporaryDirectory(prefix="arena-native-download-", dir=temp) as td, \
            tempfile.TemporaryDirectory(prefix=".arena-native-ndk-", dir=sdk / "ndk") as ns:
        stage, ndk_stage = Path(td), Path(ns)
        archives = ("cmake", "ninja") if reuse_ndk else tuple(ARCHIVES)
        for name in archives:
            fetch(name, stage / name)
        # Exact byte-verified publisher archives only, not caller-provided files.
        # Extract NDK on its own filesystem for a no-replacement publication.
        if not reuse_ndk:
            subprocess.run(["unzip", "-q", str(stage / "ndk"), "-d", str(ndk_stage)], check=True)
            verify_ndk(ndk_stage / "android-ndk-r30")
        unpack = stage / "tools"
        unpack.mkdir()
        with tarfile.open(stage / "cmake", "r:gz") as archive:
            archive.extractall(unpack, filter="data")
        (unpack / "ninja").mkdir()
        subprocess.run(["unzip", "-q", str(stage / "ninja"), "-d", str(unpack / "ninja")], check=True)
        for path in (unpack / "cmake-4.5.2-linux-x86_64/bin/cmake", unpack / "ninja/ninja"):
            require(path.is_file() and os.access(path, os.X_OK), "missing native executable")
        # No overwrite of a preinstalled toolchain. Publication is exclusive to job.
        require(not tools.exists(), "native install appeared")
        if not reuse_ndk:
            require(not ndk.exists(), "native install appeared")
            (ndk_stage / "android-ndk-r30").rename(ndk)
        unpack.rename(tools)
    if manual:
        manual_resources("after-native")
    else:
        for path in (sdk, temp):
            require(shutil.disk_usage(path).free >= RESERVE, "native disk reserve violated")
    with Path(os.environ["GITHUB_ENV"]).open("a") as out:
        for key, value in (("NDK_HOME", ndk), ("ANDROID_NDK_HOME", ndk),
                           ("ARENA_NATIVE_TOOLS_ROOT", tools)):
            print(f"{key}={value}", file=out)
    with Path(os.environ["GITHUB_PATH"]).open("a") as out:
        print(tools / "cmake-4.5.2-linux-x86_64/bin", file=out)
        print(tools / "ninja", file=out)


def version(path):
    return subprocess.check_output([str(path), "--version"], stderr=subprocess.STDOUT,
                                   timeout=15, text=True).strip()


def observe(sdk):
    sdk = Path(sdk).resolve(strict=True)
    ndk = (sdk / "ndk" / NDK).resolve(strict=True)
    require(ndk == sdk / "ndk" / NDK, "linked NDK root")
    for env in ("NDK_HOME", "ANDROID_NDK_HOME"):
        require(Path(os.environ[env]).resolve(strict=True) == ndk, "conflicting " + env)
    verify_ndk(ndk)
    root = Path(os.environ["ARENA_NATIVE_TOOLS_ROOT"]).resolve(strict=True)
    require(root == Path(os.environ["RUNNER_TEMP"]).resolve(strict=True) / "arena-native-tools",
            "unqualified native tools root")
    tools = {"cmake": contained(root, "cmake-4.5.2-linux-x86_64/bin/cmake"),
             "ninja": contained(root, "ninja/ninja")}
    for name, file in tools.items():
        selected = shutil.which(name)
        require(selected and Path(selected).resolve(strict=True) == file,
                "native PATH differs: " + name)
    for name in ("clang", "clang++", "ld.lld", "llvm-nm", "llvm-readelf"):
        contained(ndk, f"{LLVM}/bin/{name}")
        tools[name] = ndk / LLVM / "bin" / name
    versions = {name: version(path) for name, path in tools.items()
                if name in ("cmake", "ninja", "clang", "ld.lld")}
    require(versions["cmake"].splitlines()[0] == "cmake version " + CMAKE, "CMake version differs")
    require(versions["ninja"] == NINJA, "Ninja version differs")
    require(CLANG_REV in versions["clang"], "NDK Clang revision differs")
    # Bind actual selected executable bytes plus toolchain inputs and API31
    # sysroot. Not a complete installed-tree attestation or REUSE evidence.
    measured = {name: sha(file) for name, file in tools.items()}
    for name in NDK_INPUTS:
        measured[name] = sha(contained(ndk, name))
    for api in (24, 31):
        for name in ("clang", "clang++"):
            path = f"{LLVM}/bin/aarch64-linux-android{api}-{name}"
            measured[path] = sha(contained(ndk, path))
        path = f"{LLVM}/sysroot/usr/lib/aarch64-linux-android/{api}/libc.so"
        measured[path] = sha(contained(ndk, path))
    identity = hashlib.sha256(json.dumps(measured, sort_keys=True,
                                         separators=(",", ":")).encode()).hexdigest()
    return dict(versions, native_tools_sha256=identity)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["bootstrap", "verify", "manual-resources"])
    parser.add_argument("--github-output", action="store_true")
    parser.add_argument("--phase", choices=MANUAL_RESOURCE_PHASES)
    args = parser.parse_args()
    if args.command == "manual-resources":
        require(not args.github_output and args.phase, "resource observation requires phase")
        manual_resources(args.phase)
        return
    require(args.phase is None, "phase is only for manual resources")
    if args.command == "bootstrap":
        require(not args.github_output, "bootstrap has no fingerprint output")
        bootstrap()
    else:
        result = observe(os.environ["ANDROID_HOME"])
        print(json.dumps(result, sort_keys=True))
        if args.github_output:
            with Path(os.environ["GITHUB_OUTPUT"]).open("a") as out:
                print("identity=" + result["native_tools_sha256"], file=out)


if __name__ == "__main__":
    main()
