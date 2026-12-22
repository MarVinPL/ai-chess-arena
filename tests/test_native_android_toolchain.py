"""Offline native-toolchain and APK contracts; no binary is executed or built."""
import errno
import hashlib
import io
import json
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest
from unittest import mock
import warnings
import zipfile

from scripts import native_android_toolchain as native
from scripts import verify_android_native as apk
from scripts import tauri_android_module as isolated

ROOT = Path(__file__).resolve().parents[1]


class NativeToolchainTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.sdk = self.root / "sdk"
        self.ndk = self.sdk / "ndk" / native.NDK
        self.tools = self.root / "arena-native-tools"
        self.fixture_inputs = {}
        for name in native.NDK_INPUTS:
            p = self.write(self.ndk / name, name.encode())
            self.fixture_inputs[name] = native.sha(p)
        for api in (24, 31):
            for suffix in ("clang", "clang++"):
                self.write(self.ndk / native.LLVM / "bin" / f"aarch64-linux-android{api}-{suffix}", b"wrapper")
            self.write(self.ndk / native.LLVM / f"sysroot/usr/lib/aarch64-linux-android/{api}/libc.so", b"fixture")
        for name in ("clang", "clang++", "ld.lld", "llvm-nm", "llvm-readelf"):
            self.write(self.ndk / native.LLVM / "bin" / name, name.encode())
        self.cmake = self.write(self.tools / "cmake-4.5.2-linux-x86_64/bin/cmake", b"cmake fixture")
        self.ninja = self.write(self.tools / "ninja/ninja", b"ninja fixture")
        self.env = {"NDK_HOME": str(self.ndk), "ANDROID_NDK_HOME": str(self.ndk),
                    "ARENA_NATIVE_TOOLS_ROOT": str(self.tools), "RUNNER_TEMP": str(self.root)}
        self.versions = {"cmake": "cmake version 4.5.2\nfixture", "ninja": "1.13.2",
                         "clang": "Android based on r574158c clang version fixture",
                         "ld.lld": "LLD fixture"}

    def write(self, path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def observe(self, **env):
        with mock.patch.dict(os.environ, self.env | env), \
                mock.patch.object(native, "NDK_INPUTS", self.fixture_inputs), \
                mock.patch.object(native.shutil, "which", side_effect=lambda n: str(getattr(self, n))), \
                mock.patch.object(native, "version", side_effect=lambda p: self.versions[p.name]):
            return native.observe(self.sdk)

    def test_exact_native_identity_and_drift(self):
        first = self.observe()
        self.assertEqual(first["ninja"], "1.13.2")
        self.assertRegex(first["native_tools_sha256"], r"^[0-9a-f]{64}$")
        self.assertEqual(first, self.observe())
        self.cmake.write_bytes(b"changed tool bytes")
        self.assertNotEqual(first["native_tools_sha256"], self.observe()["native_tools_sha256"])
        self.versions["cmake"] = "cmake version 4.5.0"
        with self.assertRaisesRegex(ValueError, "CMake version"):
            self.observe()

    def test_mismatched_ndk_path_and_metadata_refused(self):
        other = self.root / "other"
        other.mkdir()
        with self.assertRaisesRegex(ValueError, "conflicting ANDROID_NDK_HOME"):
            self.observe(ANDROID_NDK_HOME=str(other))
        (self.ndk / "source.properties").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "NDK input differs"):
            self.observe()

    def test_path_escape_refused(self):
        path = self.ndk / native.LLVM / "bin/clang"
        path.unlink()
        path.symlink_to(self.cmake)
        with self.assertRaisesRegex(ValueError, "escapes installation"):
            self.observe()

    def test_wrong_versions_refused(self):
        for tool, bad in (("ninja", "1.12.1"), ("clang", "r0000000")):
            before = self.versions[tool]
            self.versions[tool] = bad
            with self.subTest(tool=tool), self.assertRaises(ValueError):
                self.observe()
            self.versions[tool] = before

    def test_archive_full_hash_gate(self):
        data = b"qualified archive fixture"
        record = {"ndk": ("https://example.invalid/fixture", len(data), hashlib.sha256(data).hexdigest())}
        with mock.patch.object(native, "ARCHIVES", record), \
                mock.patch.object(native, "NDK_SHA1", hashlib.sha1(data).hexdigest()):
            with mock.patch.object(native.urllib.request, "urlopen", return_value=io.BytesIO(data)):
                native.fetch("ndk", self.root / "archive")
            for i, bad in enumerate((data[:-1], data + b"x", b"x" * len(data))):
                with self.subTest(i=i), mock.patch.object(native.urllib.request, "urlopen", return_value=io.BytesIO(bad)):
                    with self.assertRaises(ValueError):
                        native.fetch("ndk", self.root / f"bad{i}")

    def test_no_bootstrap_on_unapproved_host(self):
        with mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "false"}), \
                mock.patch.object(native, "fetch") as fetch:
            with self.assertRaisesRegex(ValueError, "hosted Linux"):
                native.bootstrap()
            fetch.assert_not_called()

    def test_bootstrap_reuses_verified_preinstalled_ndk_and_refuses_tampered(self):
        runner_env = {
            "GITHUB_ACTIONS": "true",
            "RUNNER_ENVIRONMENT": "github-hosted",
            "RUNNER_OS": "Linux",
            "RUNNER_ARCH": "X64",
            "ANDROID_HOME": str(self.sdk),
            "RUNNER_TEMP": str(self.root),
            "GITHUB_ENV": str(self.root / "github_env"),
            "GITHUB_PATH": str(self.root / "github_path"),
        }
        # Remove precreated tools dir so only preinstalled NDK exists.
        import shutil, tarfile
        shutil.rmtree(self.tools)
        # Tampered preinstalled NDK must be refused before any network fetch.
        (self.ndk / "source.properties").write_bytes(b"tampered")
        with mock.patch.dict(os.environ, runner_env), \
                mock.patch.object(native.platform, "machine", return_value="x86_64"), \
                mock.patch.object(native, "NDK_INPUTS", self.fixture_inputs), \
                mock.patch.object(native, "fetch") as fetch:
            with self.assertRaisesRegex(ValueError, "NDK input differs"):
                native.bootstrap()
            fetch.assert_not_called()
        # Restore valid preinstalled NDK and verify bootstrap fetches only cmake and ninja.
        (self.ndk / "source.properties").write_bytes(b"source.properties")
        fetched = []

        def fake_fetch(name, target):
            fetched.append(name)
            if name == "cmake":
                with tarfile.open(target, "w:gz") as tf:
                    info = tarfile.TarInfo("cmake-4.5.2-linux-x86_64/bin/cmake")
                    payload = b"#!/bin/sh\n"
                    info.size = len(payload)
                    info.mode = 0o755
                    tf.addfile(info, io.BytesIO(payload))
            elif name == "ninja":
                with zipfile.ZipFile(target, "w") as zf:
                    info = zipfile.ZipInfo("ninja")
                    info.external_attr = 0o755 << 16
                    zf.writestr(info, b"#!/bin/sh\n")
            else:
                raise AssertionError(f"unexpected fetch: {name}")

        disk_ok = mock.Mock(free=native.RESERVE + 10_000_000_000)
        with mock.patch.dict(os.environ, runner_env), \
                mock.patch.object(native.platform, "machine", return_value="x86_64"), \
                mock.patch.object(native, "NDK_INPUTS", self.fixture_inputs), \
                mock.patch.object(native.shutil, "disk_usage", return_value=disk_ok), \
                mock.patch.object(native, "fetch", side_effect=fake_fetch):
            native.bootstrap()
        self.assertEqual(fetched, ["cmake", "ninja"])
        self.assertTrue((self.tools / "cmake-4.5.2-linux-x86_64/bin/cmake").is_file())
        self.assertTrue((self.tools / "ninja/ninja").is_file())
        shutil.rmtree(self.tools)
        fetched.clear()
        with mock.patch.dict(os.environ, runner_env | {
                "GITHUB_EVENT_NAME": "workflow_dispatch",
                "GITHUB_WORKFLOW_REF": native.MANUAL_WORKFLOW_REF}, clear=True), \
                mock.patch.object(native.platform, "machine", return_value="x86_64"), \
                mock.patch.object(native, "NDK_INPUTS", self.fixture_inputs), \
                mock.patch.object(native.shutil, "disk_usage") as legacy, \
                mock.patch.object(native, "manual_resources") as resources, \
                mock.patch.object(native, "fetch", side_effect=fake_fetch):
            native.bootstrap()
        self.assertEqual(fetched, ["cmake", "ninja"])
        self.assertEqual(resources.call_args_list, [mock.call("before-native"), mock.call("after-native")])
        legacy.assert_not_called()
        shutil.rmtree(self.tools)
        (self.root / "github_env").unlink()
        (self.root / "github_path").unlink()
        with mock.patch.dict(os.environ, runner_env | {
                "GITHUB_EVENT_NAME": "workflow_dispatch",
                "GITHUB_WORKFLOW_REF": native.MANUAL_WORKFLOW_REF}, clear=True), \
                mock.patch.object(native.platform, "machine", return_value="x86_64"), \
                mock.patch.object(native, "NDK_INPUTS", self.fixture_inputs), \
                mock.patch.object(native, "manual_resources",
                                  side_effect=[None, ValueError("final shortage")]), \
                mock.patch.object(native, "fetch", side_effect=fake_fetch):
            with self.assertRaisesRegex(ValueError, "final shortage"):
                native.bootstrap()
        self.assertFalse((self.root / "github_env").exists())
        self.assertFalse((self.root / "github_path").exists())

    def test_manual_context_is_exact(self):
        valid = {"GITHUB_EVENT_NAME": "workflow_dispatch",
                 "GITHUB_WORKFLOW_REF": native.MANUAL_WORKFLOW_REF}
        for overrides, expected in (
                ({}, True), ({"GITHUB_EVENT_NAME": "push"}, False),
                ({"GITHUB_EVENT_NAME": "pull_request"}, False),
                ({"GITHUB_WORKFLOW_REF": "other/warmup@refs/heads/main"}, False),
                ({"GITHUB_WORKFLOW_REF": "other/release@refs/heads/main"}, False),
                ({"GITHUB_WORKFLOW_REF": native.MANUAL_WORKFLOW_REF.replace("/main", "/other")}, False)):
            with self.subTest(overrides=overrides), mock.patch.dict(os.environ, valid | overrides, clear=True):
                self.assertEqual(native.manual_compile_context(), expected)

    def test_manual_authorization_uses_existing_guard(self):
        env = {"GITHUB_EVENT_NAME": "workflow_dispatch",
               "GITHUB_WORKFLOW_REF": native.MANUAL_WORKFLOW_REF,
               "GITHUB_ACTIONS": "true", "GITHUB_JOB": "apk",
               "GITHUB_WORKSPACE": str(ROOT)}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(native.subprocess, "run") as run:
            native.authorize_manual_resources()
            run.assert_called_once_with(["bash", str(ROOT / "scripts/android_manual_ci_guard.sh")],
                                        cwd=ROOT, check=True)
            run.side_effect = subprocess.CalledProcessError(1, ["guard"])
            with self.assertRaises(subprocess.CalledProcessError):
                native.authorize_manual_resources()
        for overrides in ({"GITHUB_JOB": "detect"}, {"GITHUB_ACTIONS": "false"},
                          {"GITHUB_WORKSPACE": str(self.root)}, {"GITHUB_EVENT_NAME": "push"},
                          {"GITHUB_WORKFLOW_REF": "other/release@refs/heads/main"}):
            with self.subTest(overrides=overrides), mock.patch.dict(os.environ, env | overrides, clear=True), \
                    mock.patch.object(native.subprocess, "run") as run:
                with self.assertRaises(ValueError):
                    native.authorize_manual_resources()
                run.assert_not_called()

    def test_resource_path_resolution(self):
        self.assertEqual(native.resource_path(str(self.root / "not-yet" / "cache")), self.root.resolve())
        with self.assertRaisesRegex(ValueError, "absolute"):
            native.resource_path("relative")

    def test_resource_mount_identity_is_fail_closed(self):
        dev = os.makedev(8, 1)
        valid = {"target": "/fixture", "source": "/dev/fixture", "fstype": "ext4", "maj:min": "8:1"}
        for entries, ok in (([valid], True), ([], False), ([valid, valid], False),
                            ([valid | {"maj:min": "8:2"}], False),
                            ([valid | {"fstype": ""}], False)):
            with self.subTest(entries=entries), mock.patch.object(
                    native.subprocess, "check_output", return_value=json.dumps({"filesystems": entries})):
                if ok:
                    self.assertEqual(native.resource_mount(self.root, dev), valid)
                else:
                    with self.assertRaises(ValueError):
                        native.resource_mount(self.root, dev)

    def resource_fixture(self):
        return {key: str(self.root) for key in ("GITHUB_WORKSPACE", "HOME", "ANDROID_HOME",
                                               "RUNNER_TEMP", "RUNNER_TOOL_CACHE")} | {
            "ImageOS": "ubuntu24", "ImageVersion": "fixture",
            "GITHUB_SHA": "a" * 40, "GITHUB_RUN_ID": "51", "GITHUB_RUN_ATTEMPT": "2",
            "GITHUB_JOB": "apk"}

    def resource_stat(self, free=6_000_000_000, inodes=1, **overrides):
        return mock.Mock(**({"f_frsize": 1, "f_bavail": free, "f_blocks": 50_000_000_000,
                             "f_favail": inodes, "f_files": 5_000_000,
                             "f_flag": 0, "f_fsid": 42} | overrides))

    def test_manual_resource_threshold_and_inode_policy(self):
        env = self.resource_fixture()
        for phase, info, ok in (
                ("before-native", self.resource_stat(), True),
                ("before-native", self.resource_stat(free=5_999_999_999), False),
                ("before-native", self.resource_stat(inodes=0), False),
                ("before-native", self.resource_stat(f_flag=os.ST_RDONLY), False),
                ("before-setup", self.resource_stat(free=0), False),
                ("before-compile", self.resource_stat(f_frsize=0), False),
                ("before-compile", self.resource_stat(f_files=0), False),
                ("after-native", self.resource_stat(free=1, inodes=1), True),
                ("final", self.resource_stat(free=1, inodes=1), True)):
            with self.subTest(phase=phase, info=info), mock.patch.dict(os.environ, env, clear=True), \
                    mock.patch.object(native, "authorize_manual_resources") as authorize, \
                    mock.patch.object(native, "resource_path", return_value=self.root), \
                    mock.patch.object(native, "resource_mount", return_value={"source": "fixture"}), \
                    mock.patch.object(native.os, "statvfs", return_value=info), \
                    mock.patch("builtins.print") as out:
                if ok:
                    native.manual_resources(phase)
                    report = json.loads(out.call_args.args[0].split(": ", 1)[1])
                    self.assertEqual(report["phase"], phase)
                    self.assertEqual(report["image"]["ImageVersion"], "fixture")
                    self.assertEqual(report["run"], "51")
                    self.assertEqual(len(report["pools"]), 1)
                    self.assertEqual(report["pools"][0]["free_inodes"], info.f_favail)
                else:
                    with self.assertRaises(ValueError):
                        native.manual_resources(phase)
                    out.assert_not_called()
                authorize.assert_called_once()

    def test_manual_shared_pools_never_add_capacity(self):
        env = self.resource_fixture()
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(native, "authorize_manual_resources"), \
                mock.patch.object(native, "resource_path", return_value=self.root), \
                mock.patch.object(native, "resource_mount", return_value={"source": "fixture"}), \
                mock.patch.object(native.os, "statvfs", side_effect=[
                    self.resource_stat(free=8_000_000_000, inodes=100),
                    self.resource_stat(free=3_000_000_000, inodes=2)] +
                    [self.resource_stat(free=8_000_000_000, inodes=100)] * 9), \
                mock.patch("builtins.print") as out:
            native.manual_resources("before-setup")
            pool = json.loads(out.call_args.args[0].split(": ", 1)[1])["pools"][0]
            self.assertEqual((pool["free_bytes"], pool["free_inodes"]), (3_000_000_000, 2))
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(native, "authorize_manual_resources"), \
                mock.patch.object(native, "resource_path", return_value=self.root), \
                mock.patch.object(native, "resource_mount", return_value={"source": "fixture"}), \
                mock.patch.object(native.os, "statvfs", side_effect=[
                    self.resource_stat(), self.resource_stat(f_fsid=43)]):
            with self.assertRaisesRegex(ValueError, "filesystem identity"):
                native.manual_resources("before-native")

    def test_manual_distinct_pools_must_each_fit_bootstrap(self):
        env = self.resource_fixture()
        paths = []
        for i in range(11):
            path = mock.Mock()
            path.stat.return_value.st_dev = 1 if i == 2 else 2
            paths.append(path)
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(native, "authorize_manual_resources"), \
                mock.patch.object(native, "resource_path", side_effect=paths), \
                mock.patch.object(native, "resource_mount", return_value={"source": "fixture"}), \
                mock.patch.object(native.os, "statvfs", return_value=self.resource_stat(free=4_000_000_000)):
            with self.assertRaisesRegex(ValueError, "headroom"):
                native.manual_resources("before-native")

    def test_manual_missing_image_or_measurement_is_not_success(self):
        env = self.resource_fixture()
        for image, fault in (("", None), ("fixture", OSError(errno.EIO, "measurement"))):
            with self.subTest(image=image), mock.patch.dict(os.environ, env | {"ImageVersion": image}, clear=True), \
                    mock.patch.object(native, "authorize_manual_resources"), \
                    mock.patch.object(native, "resource_path", return_value=self.root), \
                    mock.patch.object(native.os, "statvfs", side_effect=fault), \
                    mock.patch("builtins.print") as out:
                with self.assertRaises((ValueError, OSError)):
                    native.manual_resources("before-setup")
                out.assert_not_called()

    def test_manual_bootstrap_denial_and_enospc_are_fatal(self):
        import shutil
        shutil.rmtree(self.tools)
        env = {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted",
               "RUNNER_OS": "Linux", "RUNNER_ARCH": "X64", "ANDROID_HOME": str(self.sdk),
               "RUNNER_TEMP": str(self.root), "GITHUB_EVENT_NAME": "workflow_dispatch",
               "GITHUB_WORKFLOW_REF": native.MANUAL_WORKFLOW_REF,
               "GITHUB_ENV": str(self.root / "github_env"), "GITHUB_PATH": str(self.root / "github_path")}
        for denial in (True, False):
            with self.subTest(denial=denial), mock.patch.dict(os.environ, env, clear=True), \
                    mock.patch.object(native.platform, "machine", return_value="x86_64"), \
                    mock.patch.object(native, "NDK_INPUTS", self.fixture_inputs), \
                    mock.patch.object(native, "manual_resources",
                                      side_effect=ValueError("denied") if denial else None) as resources, \
                    mock.patch.object(native.shutil, "disk_usage") as legacy, \
                    mock.patch.object(native, "fetch", side_effect=OSError(errno.ENOSPC, "fixture full")) as fetch:
                with self.assertRaises(ValueError if denial else OSError):
                    native.bootstrap()
                resources.assert_called_once_with("before-native")
                legacy.assert_not_called()
                if denial:
                    fetch.assert_not_called()
                else:
                    fetch.assert_called_once()
                self.assertFalse((self.root / "github_env").exists())
                self.assertFalse((self.root / "github_path").exists())

    def test_legacy_callers_retain_16gb_bootstrap_gate(self):
        import shutil
        shutil.rmtree(self.tools)
        env = {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted",
               "RUNNER_OS": "Linux", "RUNNER_ARCH": "X64", "ANDROID_HOME": str(self.sdk),
               "RUNNER_TEMP": str(self.root)}
        for event, workflow in (("push", native.MANUAL_WORKFLOW_REF),
                                ("pull_request", native.MANUAL_WORKFLOW_REF),
                                ("workflow_dispatch", "other/gradle-dependencies-warmup.yml@refs/heads/main"),
                                ("workflow_dispatch", "other/worker-android-trusted-release.yml@refs/heads/main")):
            with self.subTest(event=event, workflow=workflow), mock.patch.dict(os.environ, env | {
                    "GITHUB_EVENT_NAME": event, "GITHUB_WORKFLOW_REF": workflow,
                    "FREE_RESOURCES_CONFIRMED": "true"}, clear=True), \
                    mock.patch.object(native.platform, "machine", return_value="x86_64"), \
                    mock.patch.object(native, "NDK_INPUTS", self.fixture_inputs), \
                    mock.patch.object(native.shutil, "disk_usage",
                                      return_value=mock.Mock(free=15_999_999_999)), \
                    mock.patch.object(native, "manual_resources") as resources, \
                    mock.patch.object(native, "fetch") as fetch:
                with self.assertRaisesRegex(ValueError, "native setup disk headroom"):
                    native.bootstrap()
                resources.assert_not_called()
                fetch.assert_not_called()

    def test_manual_required_roots_and_phase_refuse_missing_evidence(self):
        env = self.resource_fixture()
        with mock.patch.dict(os.environ, env | {"ANDROID_HOME": str(self.root / "missing")}, clear=True), \
                mock.patch.object(native, "authorize_manual_resources"), \
                mock.patch.object(native.os, "statvfs") as measure:
            with self.assertRaisesRegex(ValueError, "root unavailable"):
                native.manual_resources("before-setup")
            measure.assert_not_called()
        with mock.patch.object(native, "authorize_manual_resources") as authorize:
            with self.assertRaisesRegex(ValueError, "unknown resource phase"):
                native.manual_resources("resource-probe")
            authorize.assert_not_called()

    def test_reserve_and_archive_budget(self):
        self.assertEqual(native.RESERVE, 10_000_000_000)
        self.assertEqual(sum(r[1] for r in native.ARCHIVES.values()), 805_767_120)

    def test_ndk_declaration_is_exact_and_nonduplicating(self):
        for anchor in (isolated.APP_NDK_ANCHOR, isolated.LIB_NDK_ANCHOR):
            before = b"android {\n" + anchor + b"}\n"
            after = isolated.pin_ndk(before, anchor)
            self.assertEqual(after.replace(isolated.NDK_DECLARATION, b""), before)
            for bad in (before + anchor, after, b"unknown"):
                with self.assertRaises(ValueError):
                    isolated.pin_ndk(bad, anchor)


def elf_fixture(needed=("libc.so",), *, align=16384, machine=183, load_offset=0, interp=None):
    # Synthetic data only. No compiler, linker, or executable instructions.
    data = bytearray(1024)
    table = b"\0"
    offsets = []
    for name in needed:
        offsets.append(len(table))
        table += name.encode() + b"\0"
    dynamic = [(1, n) for n in offsets] + [(5, 512), (10, len(table)), (0, 0)]
    ident = b"\x7fELF\x02\x01\x01" + b"\0" * 9
    struct.pack_into("<16sHHIQQQIHHHHHH", data, 0, ident, 3, machine, 1, 0,
                     64, 0, 0, 64, 56, 2 if interp is None else 3, 0, 0, 0)
    if interp is not None:
        # PT_INTERP of a PIE executable; bytes only, nothing runs.
        data[900:900 + len(interp)] = interp
        struct.pack_into("<IIQQQQQQ", data, 176, 3, 4, 900, 900, 900,
                         len(interp), len(interp), 1)
    struct.pack_into("<IIQQQQQQ", data, 64, 1, 5, load_offset, 0, 0,
                     len(data) - load_offset, len(data), align)
    struct.pack_into("<IIQQQQQQ", data, 120, 2, 4, 256, 256, 256,
                     len(dynamic) * 16, len(dynamic) * 16, 8)
    for i, item in enumerate(dynamic):
        struct.pack_into("<qQ", data, 256 + i * 16, *item)
    data[512:512 + len(table)] = table
    return bytes(data)


class ElfTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "fixture.apk"

    def make_apk(self, libs=None, extra=()):
        libs = {n: elf_fixture() for n in apk.WORKER} if libs is None else libs
        with zipfile.ZipFile(self.path, "w", compression=zipfile.ZIP_DEFLATED) as z:
            for name, data in libs.items():
                z.writestr("lib/arm64-v8a/" + name, data)
            for name, data in extra:
                z.writestr(name, data)

    def test_all_worker_libraries_and_dependency_closure(self):
        libs = {n: elf_fixture() for n in apk.WORKER}
        libs["libarena_llama_bridge.so"] = elf_fixture(("libllama.so", "libggml-base.so", "libc.so"))
        self.make_apk(libs)
        result = apk.verify_apk(self.path)
        self.assertEqual(set(result), apk.WORKER)
        self.assertEqual(result["libarena_llama_bridge.so"], {"libllama.so", "libggml-base.so", "libc.so"})
        libs["libarena_llama_bridge.so"] = elf_fixture(("libmissing.so",))
        self.make_apk(libs)
        with self.assertRaisesRegex(ValueError, "unresolved DT_NEEDED"):
            apk.verify_apk(self.path)

    def test_invalid_load_or_machine_or_truncated_refused(self):
        for data in (elf_fixture(align=4096), elf_fixture(align=24576),
                     elf_fixture(machine=62), elf_fixture(load_offset=1), b"ELF"):
            with self.subTest(data=data[:16]), self.assertRaises(ValueError):
                apk.elf(data)

    def test_bad_dynamic_and_needed_refused(self):
        for name in ("../libc.so", "libc.so\0unexpected", "/libc.so"):
            # Embedded NUL in a string denotes its actual ELF name, so only
            # path-bearing names are invalid on this boundary.
            if "\0" in name:
                continue
            with self.subTest(name=name), self.assertRaises(ValueError):
                apk.elf(elf_fixture((name,)))
        data = bytearray(elf_fixture())
        struct.pack_into("<Q", data, 264, 99999)
        with self.assertRaisesRegex(ValueError, "DT_NEEDED offset"):
            apk.elf(data)

    def test_other_abi_missing_or_duplicate_refused(self):
        self.make_apk({})
        with self.assertRaisesRegex(ValueError, "required native"):
            apk.verify_apk(self.path)
        self.make_apk(extra=(("lib/x86_64/libbad.so", elf_fixture()),))
        with self.assertRaisesRegex(ValueError, "unexpected packaged"):
            apk.verify_apk(self.path)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            self.make_apk(extra=(("lib/arm64-v8a/libllama.so", elf_fixture()),))
        with self.assertRaisesRegex(ValueError, "duplicate APK entry"):
            apk.verify_apk(self.path)

    def test_only_the_nord_engine_may_be_a_pie_executable(self):
        linker = b"/system/bin/linker64\0"
        libs = {n: elf_fixture() for n in apk.WORKER}
        libs["libnord_engine.so"] = elf_fixture(("libc.so", "libm.so", "libdl.so"), interp=linker)
        self.make_apk(libs)
        self.assertEqual(apk.verify_apk(self.path)["libnord_engine.so"], {"libc.so", "libm.so", "libdl.so"})
        # Any other library with an interpreter, a foreign interpreter, or an
        # engine without one is refused.
        for name, data in (("libllama.so", elf_fixture(interp=linker)),
                           ("libnord_engine.so", elf_fixture(interp=b"/tmp/evil\0")),
                           ("libnord_engine.so", elf_fixture(interp=b"/system/bin/linker\0")),
                           ("libnord_engine.so", elf_fixture())):
            with self.subTest(name=name, interp=data[900:920]):
                bad = dict(libs)
                bad[name] = data
                self.make_apk(bad)
                with self.assertRaisesRegex(ValueError, "interpreter"):
                    apk.verify_apk(self.path)

    def test_supervisor_different_required_set(self):
        self.make_apk({"libarena_stop_probe.so": elf_fixture()})
        self.assertEqual(set(apk.verify_apk(self.path, "supervisor")), {"libarena_stop_probe.so"})
        with self.assertRaises(ValueError):
            apk.verify_apk(self.path)


class NativeWorkflowTests(unittest.TestCase):
    def test_five_build_paths_and_trusted_artifact_checks(self):
        for name, count in (("android-worker-apk.yml", 1),
                            ("gradle-dependencies-warmup.yml", 3),
                            ("worker-android-trusted-release.yml", 1)):
            source = (ROOT / ".github/workflows" / name).read_text()
            self.assertEqual(len([line for line in source.splitlines() if "native_android_toolchain.py" in line and line.endswith(" bootstrap")]), count)
            self.assertEqual(source.count("name: Verify selected native toolchain"), count)
            self.assertNotIn("ndk/27.2.12479018", source)
            self.assertNotIn("ndk/30.0.16248370@", source)
        s = (ROOT / ".github/workflows/worker-android-trusted-release.yml").read_text()
        build, tail = s.split("\n  attest:", 1)
        self.assertEqual(build.count('verify_android_native.py" "$apk"'), 1)
        self.assertEqual(tail.count('verify_android_native.py" "$apk"'), 3)
        self.assertEqual(tail.count("contents/scripts/verify_android_native.py?ref=$GITHUB_SHA"), 2)
        self.assertNotIn("native_android_toolchain.py", tail)
        self.assertNotIn("actions/checkout", tail)
        self.assertEqual(s.count('zipalign" -c -P 16 4'), 4)
        self.assertLess(tail.index("verify_native_record("), tail.index("attest --remote-writes"))
        self.assertLess(tail.index('verify_android_native.py" "$apk"'), tail.index("KEYSTORE_B64:"))

    def test_native_recipe_identity_and_preserved_contract(self):
        recipe = (ROOT / "remote_worker_gui/android/build_embedded_llama.sh").read_bytes()
        estimator = (ROOT / "remote_worker_gui/src-tauri/src/android_memory_estimate.rs").read_text()
        self.assertIn(hashlib.sha256(recipe).hexdigest(), estimator)
        self.assertIn(b"LLAMA_COMMIT=055a5ff6dc75d2d1bd8b98ea808ee3dac367a904", recipe)
        for token in (b"ANDROID_PLATFORM=android-31", b"ANDROID_ABI=arm64-v8a",
                      b"aarch64-linux-android31-clang++", b'--parallel 2 --target llama "${CPU_LIBS[@]}"',
                      b"-DGGML_BACKEND_DL=ON -DGGML_CPU_ALL_VARIANTS=ON",
                      b"-Wl,-z,max-page-size=16384"):
            self.assertIn(token, recipe)
        self.assertIn("--release 11", (ROOT / "tests/android/stop-supervisor-prototype/build.sh").read_text())
        self.assertIn("ndk/30.0.16248370", recipe.decode())


if __name__ == "__main__":
    unittest.main()
