"""Offline source contracts; no Gradle, Cargo, Tauri or network execution."""
import hashlib
import io
import os
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest import mock

from scripts import tauri_android_module as mod
from scripts import gradle_dependency_cache_key as cache

ROOT = Path(__file__).resolve().parents[1]
WF = ROOT / ".github/workflows"


JVM_OLD = b"".join(old + b"\n" for old, _, count in mod.JVM_TARGETS for _ in range(count))
JVM_NEW = b"".join(new + b"\n" for _, new, count in mod.JVM_TARGETS for _ in range(count))


def lifecycle_source(deprecated):
    source = b"open class Plugin {\n"
    for event in mod.LIFECYCLE_EVENTS:
        source += b"  open fun on" + event + b"(activity: AppCompatActivity) {}\n"
        if deprecated:
            source += (b"  /**\n   * Old event.\n   */\n  @Deprecated(\"use the Activity variant\")\n"
                       b"  open fun on" + event + b"() {}\n")
        source += b"  internal fun triggerOn" + event + b"() {\n    on" + event + b"(activity)\n"
        source += b"    on" + event + b"()\n  }\n" if deprecated else b"  }\n"
    return source + b"}\n"


class IsolationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.worker = self.root / "remote_worker_gui"
        self.android = self.worker / "src-tauri/gen/android"
        self.staging = self.root / "stage"
        self.staging.mkdir()
        (self.android / "app").mkdir(parents=True)
        self.sources = {"build.gradle.kts": b'plugins {\n    id("org.jetbrains.kotlin.android")\n}\n' + mod.LIB_NDK_ANCHOR + JVM_OLD,
                        "src/main/java/app/tauri/Test.kt": b"// unchanged Kotlin source\n",
                        "consumer-rules.pro": b"# keep\n",
                        mod.REFLECTION: b"// fixture traversal\n" + mod.REFLECTION_OLD,
                        mod.BACK_PLUGIN: b"// fixture delegation\n          this.isEnabled = false\n" +
                                         mod.BACK_OLD + b"          updateCallback()\n",
                        mod.LIFECYCLE_PLUGIN: lifecycle_source(True)}
        self.root_gradle = b'buildscript {\n' + mod.KGP_CLASSPATH + b'}\n'
        self.flags = b"# unchanged properties\n" + mod.PROGUARD_OPT_OUT + b"".join(mod.OPT_OUTS)
        self.app_rules = b"# original app rules\n"
        self.app = (b'plugins {\n' + mod.KOTLIN_PLUGIN + b'}\n' +
                    mod.APP_NDK_ANCHOR + mod.APP_PROGUARD_OLD + JVM_OLD + b'compileSdk = 37\napply(from = file("tauri.build.gradle.kts"))\n')
        self.rust_plugin = b"fixture Rust plugin"
        self.migrated_app = mod.pin_ndk(self.app.replace(mod.KOTLIN_PLUGIN, b""), mod.APP_NDK_ANCHOR).replace(mod.APP_PROGUARD_OLD, mod.APP_PROGUARD_NEW).replace(JVM_OLD, JVM_NEW)
        self.migrated = dict(self.sources, **{
            "build.gradle.kts": mod.pin_ndk(self.sources["build.gradle.kts"].replace(mod.KOTLIN_PLUGIN, b""), mod.LIB_NDK_ANCHOR).replace(JVM_OLD, JVM_NEW),
            mod.REFLECTION: self.sources[mod.REFLECTION].replace(mod.REFLECTION_OLD, mod.REFLECTION_NEW),
            mod.BACK_PLUGIN: self.sources[mod.BACK_PLUGIN].replace(mod.BACK_OLD, mod.BACK_NEW),
            mod.LIFECYCLE_PLUGIN: lifecycle_source(False)})
        def pair(data, after):
            return mod.digest(data), mod.digest(after)
        for name, value in (
            ("ROOT_SHA", pair(self.root_gradle, self.root_gradle.replace(mod.KGP_CLASSPATH, b""))),
            ("FLAGS_SHA", pair(self.flags, b"# unchanged properties\n")),
            ("APP_RULES_SHA", mod.digest(self.app_rules)),
            ("REFLECTION_SHA", mod.digest(self.sources[mod.REFLECTION].replace(mod.REFLECTION_OLD, mod.REFLECTION_NEW))),
            ("BACK_SHA", mod.digest(self.sources[mod.BACK_PLUGIN].replace(mod.BACK_OLD, mod.BACK_NEW))),
            ("APP_SHA", pair(self.app, self.migrated_app)),
            ("LIB_MIGRATED_SHA", mod.digest(self.migrated["build.gradle.kts"])),
            ("LIFECYCLE_SHA", mod.digest(self.migrated[mod.LIFECYCLE_PLUGIN])),
            ("normalize_app", lambda data: data),
            ("qualify_rust_plugin", lambda data: mod.require(data == self.rust_plugin, "unknown Rust plugin template")),
        ):
            patch = mock.patch.object(mod, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.archive = self.make_archive()
        for name, value in (("ARCHIVE_SIZE", len(self.archive)),
                            ("ARCHIVE_SHA256", mod.digest(self.archive)),
                            ("EXPECTED", {p: mod.digest(b) for p, b in self.sources.items()})):
            patch = mock.patch.object(mod, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.write_project(self.worker)
        (self.staging / mod.ARCHIVE).write_bytes(self.archive)

    def make_archive(self, extras=()):
        with io.BytesIO() as data:
            with tarfile.open(fileobj=data, mode="w:gz") as t:
                for name, content in self.sources.items():
                    info = tarfile.TarInfo(mod.PREFIX + name)
                    info.mode = 0o644
                    info.size = len(content)
                    t.addfile(info, io.BytesIO(content))
                for info, payload in extras:
                    t.addfile(info, io.BytesIO(payload) if info.isfile() else None)
            return data.getvalue()

    def write_project(self, worker):
        android = worker / "src-tauri/gen/android"
        (android / "app").mkdir(parents=True, exist_ok=True)
        (android / "settings.gradle").write_bytes(mod.OLD_SETTINGS)
        (android / "gradle.properties").write_bytes(self.flags)
        (android / "build.gradle.kts").write_bytes(self.root_gradle)
        (android / "app/build.gradle.kts").write_bytes(self.app)
        (android / mod.APP_RULES).write_bytes(self.app_rules)
        rust = android / "buildSrc/src/main/kotlin/RustPlugin.kt"
        rust.parent.mkdir(parents=True, exist_ok=True)
        rust.write_bytes(self.rust_plugin)
        (worker / "src-tauri/Cargo.lock").write_text(
            '[[package]]\nname = "tauri"\nversion = "' + mod.VERSION +
            '"\nchecksum = "' + mod.ARCHIVE_SHA256 +
            '"\nsource = "registry+https://github.com/rust-lang/crates.io-index"\n')
        with (worker / "src-tauri/Cargo.lock").open("a") as f:
            for name, version, checksum in (
                ("tauri-build", "2.8.1", "a797d51e2e7e59c3679aa4b32019ce5c6c21769eaf05846364d41024c76ab9c1"),
                ("tauri-utils", "2.11.1", "08abe4436b8c4f1e616aa25f54e226bb51342fe490472cdf65465c814ab62015"),
            ):
                f.write(f'\n[[package]]\nname = "{name}"\nversion = "{version}"\n'
                        f'checksum = "{checksum}"\nsource = "registry+https://github.com/rust-lang/crates.io-index"\n')
        (worker / "package-lock.json").write_text(
            '{"packages":{"node_modules/@tauri-apps/cli":{"version":"2.13.1","integrity":"sha512-fixture"}}}')

    def generated(self, path="/cargo/registry/src/index/tauri-2.13.1/mobile/android"):
        (self.android / "tauri.settings.gradle").write_text(
            mod.DECLARATION_START + path + mod.DECLARATION_END)
        (self.android / "app/tauri.build.gradle.kts").write_text(mod.DEPENDENCIES)

    def prepare(self):
        mod.prepare(self.worker, self.staging)

    def snapshot(self):
        return {p.relative_to(self.android).as_posix(): (p.read_bytes(), p.stat().st_mtime_ns)
                for p in self.android.rglob("*") if p.is_file()}

    def test_isolation_and_idempotence(self):
        lock = (self.worker / "src-tauri/Cargo.lock").read_bytes()
        before = self.snapshot()
        fake_cargo = self.root / "cargo"
        fake_cargo.mkdir()
        original = fake_cargo / "build.gradle.kts"
        original.write_bytes(b"untouched registry")
        with mock.patch.dict(os.environ, {"CARGO_HOME": str(fake_cargo)}), \
                mock.patch.object(mod.urllib.request, "urlopen", side_effect=AssertionError("network forbidden")):
            self.prepare()
            first = self.snapshot()
            self.prepare()
            self.assertEqual(self.snapshot(), first)
        self.assertEqual(original.read_bytes(), b"untouched registry")
        self.assertEqual((self.worker / "src-tauri/Cargo.lock").read_bytes(), lock)
        for name, data in before.items():
            if name not in ("settings.gradle", "build.gradle.kts", "gradle.properties", "app/build.gradle.kts"):
                self.assertEqual(first[name], data)
        for name, data in self.migrated.items():
            self.assertEqual((self.android / mod.MODULE / name).read_bytes(), data)
        self.assertEqual(mod.verify(self.worker)[mod.MANIFEST], mod.digest(mod.manifest_bytes()))
        self.assertIn(b"new File(settingsDir, 'arena-tauri-android')", mod.SETTINGS)
        self.assertIn(b"project(':tauri-android').projectDir = arenaModuleDir", mod.SETTINGS)
        self.assertNotIn(b"apply from", mod.SETTINGS)

    def test_migration_removes_only_qualified_lines(self):
        self.prepare()
        self.assertEqual((self.android / "app/build.gradle.kts").read_bytes(), self.migrated_app)
        self.assertEqual((self.android / "gradle.properties").read_bytes(), b"# unchanged properties\n")
        self.assertEqual((self.android / "build.gradle.kts").read_bytes(),
                         self.root_gradle.replace(mod.KGP_CLASSPATH, b""))
        self.assertEqual((self.android / "buildSrc/src/main/kotlin/RustPlugin.kt").read_bytes(), self.rust_plugin)
        self.assertEqual(mod.verify(self.worker)[mod.MODULE + "/build.gradle.kts"], mod.LIB_MIGRATED_SHA)

    def test_proguard_required_rules_and_reflection_exact_delta(self):
        rules = self.android / mod.APP_RULES
        rules.unlink()
        before = self.snapshot()
        with self.assertRaises((OSError, ValueError)):
            self.prepare()
        self.assertEqual(self.snapshot(), before)
        rules.write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "app ProGuard"):
            self.prepare()
        rules.write_bytes(self.app_rules)
        self.prepare()
        self.assertEqual(rules.read_bytes(), self.app_rules)
        self.assertEqual((self.android / mod.MODULE / "consumer-rules.pro").read_bytes(),
                         self.sources["consumer-rules.pro"])
        reflection = self.android / mod.MODULE / mod.REFLECTION
        self.assertEqual(reflection.read_bytes().replace(mod.REFLECTION_NEW, mod.REFLECTION_OLD),
                         self.sources[mod.REFLECTION])
        result = mod.verify(self.worker)
        self.assertEqual(result[mod.APP_RULES], mod.APP_RULES_SHA)
        self.assertEqual(result[mod.MODULE + "/" + mod.REFLECTION], mod.REFLECTION_SHA)
        reflection.write_bytes(self.sources[mod.REFLECTION])
        with self.assertRaises(ValueError):
            mod.verify(self.worker)
        reflection.write_bytes(self.sources[mod.REFLECTION].replace(mod.REFLECTION_OLD, mod.REFLECTION_NEW))
        rules.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "app ProGuard"):
            mod.verify(self.worker)

    def test_back_exact_delta_and_manifest(self):
        self.prepare()
        target = self.android / mod.MODULE / mod.BACK_PLUGIN
        original = self.sources[mod.BACK_PLUGIN]
        self.assertEqual(target.read_bytes().replace(mod.BACK_NEW, mod.BACK_OLD, 1), original)
        self.assertIn(b"          this.isEnabled = false\n" + mod.BACK_NEW +
                      b"          updateCallback()\n", target.read_bytes())
        self.assertEqual(mod.verify(self.worker)[mod.MODULE + "/" + mod.BACK_PLUGIN], mod.BACK_SHA)
        self.assertIn(mod.BACK_SHA.encode(), mod.manifest_bytes())
        self.assertIn(mod.EXPECTED[mod.BACK_PLUGIN].encode(), mod.manifest_bytes())
        self.assertNotIn(b"finally", target.read_bytes())
        target.write_bytes(original)
        with self.assertRaisesRegex(ValueError, "isolated module source differs"):
            mod.verify(self.worker)

    def test_lifecycle_and_jvm_target_exact_delta(self):
        self.prepare()
        self.assertEqual((self.android / mod.MODULE / mod.LIFECYCLE_PLUGIN).read_bytes(),
                         lifecycle_source(False))
        self.assertIn(mod.EXPECTED[mod.LIFECYCLE_PLUGIN].encode(), mod.manifest_bytes())
        for name in ("app/build.gradle.kts", mod.MODULE + "/build.gradle.kts"):
            data = (self.android / name).read_bytes()
            self.assertIn(JVM_NEW, data)
            self.assertNotIn(b"1_8", data)
        for data in (JVM_OLD + JVM_OLD, JVM_NEW, JVM_OLD.replace(b"JvmTarget.JVM_1_8", b"")):
            with self.subTest(data=data), self.assertRaisesRegex(ValueError, "JVM target"):
                mod.raise_jvm_target(data)

    def test_plugin_using_removed_lifecycle_event_refused(self):
        for event in mod.LIFECYCLE_EVENTS:
            files = dict(self.sources, **{"src/main/java/app/tauri/Other.kt":
                                          b"  override fun on" + event + b"() {}\n"})
            with self.subTest(event=event), self.assertRaisesRegex(ValueError, "removed lifecycle"):
                mod.migrate_lifecycle(files)
        files = dict(self.sources, **{mod.LIFECYCLE_PLUGIN: lifecycle_source(True) + b"// drift"})
        with self.assertRaisesRegex(ValueError, "lifecycle input"):
            mod.migrate_lifecycle(files)

    def test_unknown_back_and_partial_delegation_refused(self):
        source = self.sources[mod.BACK_PLUGIN]
        for data in (source + b"// drift", source.replace(mod.BACK_OLD, mod.BACK_NEW),
                     source.replace(b"this.isEnabled = false", b"this.isEnabled = true"),
                     source + mod.BACK_OLD):
            with self.subTest(data=data), self.assertRaises(ValueError):
                mod.migrate_back(data)
        # Even a qualified input digest is insufficient without the exact
        # disable/dispatch/update sequence.
        drift = source.replace(b"          updateCallback()\n", b"")
        with mock.patch.object(mod, "EXPECTED", dict(mod.EXPECTED, **{mod.BACK_PLUGIN: mod.digest(drift)})):
            with self.assertRaisesRegex(ValueError, "delegation sequence"):
                mod.migrate_back(drift)

    def test_back_missing_from_archive_refused(self):
        files = dict(self.sources)
        del files[mod.BACK_PLUGIN]
        with self.assertRaises((KeyError, ValueError)):
            mod.migrate_library(files)

    def test_extra_rule_refused_before_writes_and_build_outputs_excluded(self):
        extra = self.android / "app/src/extra.pro"
        extra.parent.mkdir()
        extra.write_text("# unknown rule")
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, "additional app ProGuard"):
            self.prepare()
        self.assertEqual(self.snapshot(), before)
        extra.unlink()
        build = self.android / "app/build"
        build.mkdir()
        (build / "generated.pro").write_text("# output, not a source")
        self.prepare()
        app = (self.android / "app/build.gradle.kts").read_bytes()
        self.assertIn(mod.APP_PROGUARD_NEW, app)
        self.assertNotIn(mod.APP_PROGUARD_OLD, app)
        self.assertIn(b'check(file("proguard-rules.pro").canonicalFile in arenaProguardFiles && arenaProguardFiles.all { it in allowedProguardFiles })', app)
        mod.verify(self.worker)
        extra.write_text("# unexpected later rule")
        with self.assertRaisesRegex(ValueError, "additional app ProGuard"):
            mod.verify(self.worker)

    def test_missing_consumer_rules_and_unknown_reflection_refused(self):
        files = dict(self.sources)
        del files["consumer-rules.pro"]
        with self.assertRaises((KeyError, ValueError)):
            mod.migrate_library(files)
        files = dict(self.sources)
        files[mod.REFLECTION] += b"// drift"
        with self.assertRaisesRegex(ValueError, "reflection input"):
            mod.migrate_library(files)

    def test_migration_unknown_or_partial_inputs_fail_before_writes(self):
        for name in ("app/build.gradle.kts", "build.gradle.kts", "gradle.properties",
                     "buildSrc/src/main/kotlin/RustPlugin.kt"):
            with self.subTest(name=name):
                p = self.android / name
                original = p.read_bytes()
                p.write_bytes(original + b"\nunknown input")
                before = self.snapshot()
                with self.assertRaises(ValueError):
                    self.prepare()
                self.assertEqual(self.snapshot(), before)
                p.write_bytes(original)
        (self.android / "gradle.properties").write_bytes(self.flags.replace(mod.OPT_OUTS[0], b""))
        before = self.snapshot()
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertEqual(self.snapshot(), before)

    def test_post_migration_reversion_is_refused(self):
        self.prepare()
        (self.android / "gradle.properties").write_bytes(self.flags)
        with self.assertRaises(ValueError):
            mod.verify(self.worker)

    def test_independent_regenerations_stable_key(self):
        self.prepare()
        first = cache.cache_key(self.root, "Linux", "X64", {"fixture": "toolchain"})
        other = self.root / "other"
        worker = other / "remote_worker_gui"
        self.write_project(worker)
        mod.prepare(worker, self.staging)
        self.assertEqual(first, cache.cache_key(other, "Linux", "X64", {"fixture": "toolchain"}))
        self.assertEqual(mod.verify(self.worker), mod.verify(worker))

    def test_generated_path_rewrites_are_data_not_binding_changes(self):
        self.generated()
        self.prepare()
        before = mod.verify(self.worker, generated=True)
        self.generated("/different/cargo/tauri-2.13.1/mobile/android")
        self.assertEqual(mod.verify(self.worker, generated=True), before)
        self.assertEqual((self.android / "settings.gradle").read_bytes(), mod.SETTINGS)
        self.generated("/wrong/tauri-2.12.7/mobile/android")
        with self.assertRaisesRegex(ValueError, "unqualified generated"):
            mod.verify(self.worker, generated=True)

    def test_unknown_module_or_dependency_refused_before_write(self):
        self.generated()
        for name, extra in (("tauri.settings.gradle", "\ninclude ':unreviewed'\n"),
                            ("app/tauri.build.gradle.kts", "\n// unexpected dependency code\n")):
            with self.subTest(name=name):
                self.generated()
                p = self.android / name
                p.write_text(p.read_text() + extra)
                before = self.snapshot()
                with self.assertRaises(ValueError):
                    self.prepare()
                self.assertEqual(before, self.snapshot())

    def test_missing_and_partial_generation_refused(self):
        self.prepare()
        with self.assertRaisesRegex(ValueError, "incomplete generated"):
            mod.verify(self.worker, generated=True)
        self.generated()
        (self.android / "app/tauri.build.gradle.kts").unlink()
        with self.assertRaisesRegex(ValueError, "incomplete generated"):
            mod.verify(self.worker)

    def test_bad_archive_and_lock_refused(self):
        path = self.staging / mod.ARCHIVE
        path.write_bytes(b"wrong")
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, "archive identity"):
            self.prepare()
        self.assertEqual(before, self.snapshot())
        path.write_bytes(self.archive)
        lock = self.worker / "src-tauri/Cargo.lock"
        lock.write_text(lock.read_text() + '\n[[package]]\nname="tauri-plugin-unknown"\nversion="1"\n')
        with self.assertRaisesRegex(ValueError, "plugin graph"):
            self.prepare()

    def test_only_pinned_desktop_only_updater_plugin_is_qualified(self):
        # Issue #724: the updater has no Android sources and must be desktop-only.
        lock = self.worker / "src-tauri/Cargo.lock"
        manifest = self.worker / "src-tauri/Cargo.toml"
        version, checksum = mod.DESKTOP_UPDATER
        entry = (f'\n[[package]]\nname = "tauri-plugin-updater"\nversion = "{version}"\n'
                 f'checksum = "{checksum}"\nsource = "registry+https://github.com/rust-lang/crates.io-index"\n')
        base_lock = lock.read_text()
        desktop = "[dependencies]\nserde = \"1\"\n\n" + mod.DESKTOP_UPDATER_SECTION + "\n" + mod.DESKTOP_UPDATER_DECL + "\n"
        lock.write_text(base_lock + entry)
        manifest.write_text(desktop)
        mod.lock_identity(self.worker)
        for bad_manifest in (
            "[dependencies]\n" + mod.DESKTOP_UPDATER_DECL + "\n",
            desktop + "\n[dependencies]\n" + mod.DESKTOP_UPDATER_DECL + "\n",
            "[dependencies]\nserde = \"1\"\n",
        ):
            with self.subTest(manifest=bad_manifest):
                manifest.write_text(bad_manifest)
                with self.assertRaisesRegex(ValueError, "desktop-only"):
                    mod.lock_identity(self.worker)
        manifest.write_text(desktop)
        for bad_lock in (entry.replace(checksum, "0" * 64), entry.replace(version, "2.14.0"),
                         entry + entry.replace("tauri-plugin-updater", "tauri-plugin-shell")):
            with self.subTest(lock=bad_lock[:60]):
                lock.write_text(base_lock + bad_lock)
                with self.assertRaisesRegex(ValueError, "plugin graph"):
                    mod.lock_identity(self.worker)

    def test_archive_traversal_duplicate_and_link_refused(self):
        for name, kind in (("../outside", tarfile.REGTYPE),
                           ("build.gradle.kts", tarfile.REGTYPE),
                           ("src/link", tarfile.SYMTYPE)):
            with self.subTest(name=name):
                info = tarfile.TarInfo(mod.PREFIX + name)
                info.type = kind
                info.mode = 0o644
                info.linkname = "/outside"
                bad = self.make_archive([(info, b"")])
                with mock.patch.object(mod, "ARCHIVE_SIZE", len(bad)), \
                        mock.patch.object(mod, "ARCHIVE_SHA256", mod.digest(bad)):
                    with self.assertRaises(ValueError):
                        mod.archive_files(bad)

    def test_unqualified_generator_and_missing_app_binding_refused(self):
        lock = self.worker / "src-tauri/Cargo.lock"
        original = lock.read_text()
        lock.write_text(original.replace('version = "2.8.1"', 'version = "2.8.2"'))
        with self.assertRaisesRegex(ValueError, "tauri-build crate lock"):
            self.prepare()
        lock.write_text(original)
        app = self.android / "app/build.gradle.kts"
        old = app.read_text()
        for value in ("compileSdk = 37\n", old + old):
            app.write_text(value)
            before = self.snapshot()
            with self.assertRaisesRegex(ValueError, "app dependency binding"):
                self.prepare()
            self.assertEqual(self.snapshot(), before)
        app.write_text(old)
        self.prepare()

    def test_partial_and_unknown_settings_refused(self):
        (self.android / mod.MODULE).mkdir()
        with self.assertRaisesRegex(ValueError, "partial"):
            self.prepare()
        (self.android / mod.MODULE).rmdir()
        settings = self.android / "settings.gradle"
        settings.write_bytes(b"unknown")
        with self.assertRaisesRegex(ValueError, "unknown source"):
            self.prepare()
        settings.write_bytes(mod.OLD_SETTINGS)
        (self.android / "settings.gradle.kts").write_bytes(b"other")
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            self.prepare()

    def test_actual_bytes_and_manifest_drift_refused(self):
        self.prepare()
        for name in (mod.MANIFEST, mod.MODULE + "/src/main/java/app/tauri/Test.kt", "settings.gradle"):
            with self.subTest(name=name):
                path = self.android / name
                previous = path.read_bytes()
                path.write_bytes(previous + b"\nchanged")
                with self.assertRaises(ValueError):
                    mod.verify(self.worker)
                path.write_bytes(previous)
        extra = self.android / mod.MODULE / "unexpected.kt"
        extra.write_text("extra")
        with self.assertRaisesRegex(ValueError, "unknown module file"):
            mod.verify(self.worker)
        extra.unlink()
        self.assertEqual(mod.verify(self.worker)[mod.MANIFEST], mod.digest(mod.manifest_bytes()))

    def test_links_and_output_scope(self):
        self.prepare()
        p = self.android / mod.MODULE / "consumer-rules.pro"
        original = p.read_bytes()
        p.unlink()
        target = self.root / "external"
        target.write_bytes(original)
        p.symlink_to(target)
        with self.assertRaises(ValueError):
            mod.verify(self.worker)
        p.unlink()
        os.link(target, p)
        with self.assertRaises(ValueError):
            mod.verify(self.worker)
        p.unlink()
        p.write_bytes(original)
        p.chmod(0o644)
        build = self.android / mod.MODULE / "build"
        build.mkdir()
        (build / "output").write_bytes(b"not a source input")
        with self.assertRaises(ValueError):
            mod.verify(self.worker)
        before = mod.verify(self.worker, allow_build=True)
        (build / "output").write_bytes(b"changed")
        self.assertEqual(mod.verify(self.worker, allow_build=True), before)

    def test_forged_manifest_does_not_authorize_changed_source(self):
        self.prepare()
        source = self.android / mod.MODULE / "consumer-rules.pro"
        old = mod.digest(source.read_bytes())
        source.write_bytes(b"changed")
        manifest = self.android / mod.MANIFEST
        manifest.write_text(manifest.read_text().replace(old, mod.digest(source.read_bytes())))
        with self.assertRaisesRegex(ValueError, "manifest differs"):
            mod.verify(self.worker)

    def test_changed_module_bytes_are_seen_in_generated_project_measurement(self):
        from scripts import worker_build_measurements as measurement
        self.prepare()
        (self.android / "app/src/main").mkdir(parents=True)
        (self.android / "app/src/main/AndroidManifest.xml").write_text("manifest")
        key = cache.cache_key(self.root, "Linux", "X64", {})
        before = measurement.measure_generated_project(self.android, key)
        (self.android / mod.MODULE / "consumer-rules.pro").write_bytes(b"changed")
        after = measurement.measure_generated_project(self.android, key)
        self.assertNotEqual(before["generated_project"], after["generated_project"])
        with self.assertRaises(ValueError):
            mod.verify(self.worker)

    def test_v3_manifest_is_actual_input(self):
        self.prepare()
        key = cache.cache_key(self.root, "Linux", "X64", {})
        manifest = self.android / mod.MANIFEST
        manifest.write_bytes(manifest.read_bytes() + b"\n# different source identity")
        self.assertNotEqual(cache.cache_key(self.root, "Linux", "X64", {}), key)
        with self.assertRaises(ValueError):
            mod.verify(self.worker)


class MigrationNormalizationTests(unittest.TestCase):
    def test_exact_app_variable_normalization(self):
        data = (b'android {\n' + mod.NATIVE_PACKAGING +
                b'    compileSdk {\n    }\n'
                b'        minSdk = 24\n'
                b'    rootDirRel = "../../.."\n' +
                b"".join(b'                jniLibs.keepDebugSymbols.add("*/' + abi + b'/*.so")\n'
                         for abi in (b"arm64-v8a", b"armeabi-v7a", b"x86", b"x86_64")) + mod.PROBE)
        normalized = mod.normalize_app(data)
        self.assertIn(b"minSdk = @MIN@", normalized)
        self.assertIn(b'rootDirRel = "@ROOT@"', normalized)
        self.assertIn(b"                @ABI@\n", normalized)
        self.assertNotIn(mod.NATIVE_PACKAGING, normalized)
        for malformed in (data.replace(b"minSdk = 24", b"minSdk = unknown"),
                          data.replace(b'rootDirRel = "../../.."', b'rootDirRel = "/external"'),
                          data.replace(b"arm64-v8a", b"x86"),
                          data.replace(b"android {\n" + mod.NATIVE_PACKAGING,
                                       mod.NATIVE_PACKAGING + b"android {\n")):
            with self.subTest(data=malformed), self.assertRaises(ValueError):
                mod.normalize_app(malformed)

    def test_release_variant_edit_is_the_only_accepted_build_type_change(self):
        abi = b"".join(b'                jniLibs.keepDebugSymbols.add("*/' + name + b'/*.so")\n'
                       for name in (b"arm64-v8a", b"armeabi-v7a", b"x86", b"x86_64"))
        base = b'        minSdk = 24\n    rootDirRel = "../../.."\n' + abi
        original = mod.normalize_app(base + mod.RELEASE_TYPE)
        self.assertEqual(mod.normalize_app(base + mod.RELEASE_TYPE_SET), original)
        changed = mod.RELEASE_TYPE_SET.replace(b"isDebuggable = false", b"isDebuggable = true")
        self.assertNotEqual(mod.normalize_app(base + changed), original)

    def test_only_the_pinned_firebase_dependency_is_accepted(self):
        base = (b'android {\n        minSdk = 24\n    rootDirRel = "../../../"\n' +
                b"".join(b'                jniLibs.keepDebugSymbols.add("*/' + abi + b'/*.so")\n'
                         for abi in (b"arm64-v8a", b"armeabi-v7a", b"x86", b"x86_64")) + b"}\n")
        empty = b"\ndependencies {\n}\n"
        original = mod.normalize_app(base + empty)
        added = base + b"\ndependencies {\n" + mod.FIREBASE + b"}\n"
        self.assertEqual(mod.normalize_app(added), original)
        self.assertNotEqual(mod.normalize_app(added.replace(b"26.0.3", b"26.0.4")), original)
        with self.assertRaises(ValueError):
            mod.normalize_app(base + empty + mod.FIREBASE)
        injector = (ROOT / "remote_worker_gui/android/inject_package_installer.py").read_text()
        self.assertIn(mod.FIREBASE.decode().strip(), injector)

    def test_rust_mapping_and_source_identity(self):
        template = (b"val defaultAbiList = listOf(@abi-list@);\n"
                    b"val defaultArchList = listOf(@arch-list@);\n"
                    b"targets ?: listOf(@target-list@)\n"
                    b"extensions.configure<ApplicationExtension> { }\n")
        rendered = (template.replace(b"@abi-list@", b'"arm64-v8a", "armeabi-v7a", "x86", "x86_64"')
                    .replace(b"@arch-list@", b'"arm64", "arm", "x86", "x86_64"')
                    .replace(b"@target-list@", b'"aarch64", "armv7", "i686", "x86_64"'))
        with mock.patch.object(mod, "RUST_NORMALIZED_SHA", mod.digest(template)):
            mod.qualify_rust_plugin(rendered)
            for bad in (rendered.replace(b'"aarch64"', b'"aarch64-linux-android"'),
                        rendered.replace(b'"arm64", "arm"', b'"arm", "arm64"'),
                        rendered.replace(b'"arm64", "arm"', b'"arm64" "arm"'),
                        rendered + b"\napplicationVariants.all {}\n"):
                with self.subTest(data=bad), self.assertRaises(ValueError):
                    mod.qualify_rust_plugin(bad)

    def test_generator_dependency_script_has_no_final_newline(self):
        self.assertTrue(mod.DEPENDENCIES.endswith("\n}"))
        self.assertFalse(mod.DEPENDENCIES.endswith("\n"))


class WorkflowTests(unittest.TestCase):
    def test_active_build_paths(self):
        for name, prep, builds in (("android-worker-apk.yml", 1, 1),
                                    ("gradle-dependencies-warmup.yml", 2, 3),
                                    ("worker-android-trusted-release.yml", 1, 1)):
            with self.subTest(workflow=name):
                s = (WF / name).read_text()
                self.assertEqual(s.count("tauri_android_module.py" + ('"' if name.startswith("worker-android-trusted") else '') + " prepare"), prep)
                self.assertEqual(s.count(" verify --worker . --generated --allow-build"), builds)
                for i, line in enumerate(s.splitlines()):
                    if "npx --no-install tauri android build --apk" in line:
                        self.assertIn("tauri_android_module.py", s.splitlines()[i-1])
                        self.assertIn("verify --worker .", s.splitlines()[i-1])
        release = (WF / "worker-android-trusted-release.yml").read_text()
        build, tail = release.split("\n  attest:", 1)
        self.assertIn("scripts/tauri_android_module.py", build)
        self.assertIn("contents/$file?ref=$GITHUB_SHA", build)
        self.assertNotIn("../scripts/tauri_android_module.py", build)
        self.assertNotIn("tauri_android_module.py", tail)

    def test_warm_stages_once(self):
        local = (ROOT / "scripts/gradle_local_cold_warm.sh").read_text()
        self.assertEqual(local.count('"$module_helper" stage'), 1)
        self.assertNotIn('"$module_helper" stage', local.split("export CARGO_NET_OFFLINE=true", 1)[1])
        self.assertIn('"$module_helper" prepare --worker . --staging "$base/toolchain"', local)
        self.assertEqual(local.count('"$module_helper" verify --worker . --generated --allow-build'), 3)


if __name__ == "__main__":
    unittest.main()
