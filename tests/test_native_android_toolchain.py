"""Offline native-toolchain and APK contracts; no binary is executed or built."""
import hashlib
import io
import json
import os
from pathlib import Path
import struct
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
        self.cmake = self.write(self.tools / "cmake-4.5.1-linux-x86_64/bin/cmake", b"cmake fixture")
        self.ninja = self.write(self.tools / "ninja/ninja", b"ninja fixture")
        self.env = {"NDK_HOME": str(self.ndk), "ANDROID_NDK_HOME": str(self.ndk),
                    "ARENA_NATIVE_TOOLS_ROOT": str(self.tools), "RUNNER_TEMP": str(self.root)}
        self.versions = {"cmake": "cmake version 4.5.1\nfixture", "ninja": "1.13.2",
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
                    info = tarfile.TarInfo("cmake-4.5.1-linux-x86_64/bin/cmake")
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
        self.assertTrue((self.tools / "cmake-4.5.1-linux-x86_64/bin/cmake").is_file())
        self.assertTrue((self.tools / "ninja/ninja").is_file())

    def test_reserve_and_archive_budget(self):
        self.assertEqual(native.RESERVE, 10_000_000_000)
        self.assertEqual(sum(r[1] for r in native.ARCHIVES.values()), 805_777_263)

    def test_ndk_declaration_is_exact_and_nonduplicating(self):
        for anchor in (isolated.APP_NDK_ANCHOR, isolated.LIB_NDK_ANCHOR):
            before = b"android {\n" + anchor + b"}\n"
            after = isolated.pin_ndk(before, anchor)
            self.assertEqual(after.replace(isolated.NDK_DECLARATION, b""), before)
            for bad in (before + anchor, after, b"unknown"):
                with self.assertRaises(ValueError):
                    isolated.pin_ndk(bad, anchor)


def elf_fixture(needed=("libc.so",), *, align=16384, machine=183, load_offset=0):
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
                     64, 0, 0, 64, 56, 2, 0, 0, 0)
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
        self.assertIn(b"LLAMA_COMMIT=b1b770d90d94cad9e9ea5b993bdbc383a522fb28", recipe)
        for token in (b"ANDROID_PLATFORM=android-31", b"ANDROID_ABI=arm64-v8a",
                      b"aarch64-linux-android31-clang++", b"--parallel 2 --target llama",
                      b"-Wl,-z,max-page-size=16384"):
            self.assertIn(token, recipe)
        self.assertIn("--release 11", (ROOT / "tests/android/stop-supervisor-prototype/build.sh").read_text())
        self.assertIn("ndk/30.0.16248370", recipe.decode())


if __name__ == "__main__":
    unittest.main()
