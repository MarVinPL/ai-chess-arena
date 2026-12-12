"""Synthetic, dependency-free contract regressions; no device or real APK."""
import copy
import hashlib
import json
import os
import struct
import tempfile
import unittest
import zlib
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from tools import android_release_registry as registry
from tools import visual_preview as vp

SHA = "a" * 40
WORKFLOW = "b" * 40
HASH = "c" * 64
NOW = datetime(2026, 12, 2, 20, tzinfo=timezone.utc)
APK = b"synthetic APK test bytes, not a package"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def chunk(kind, data):
    return (struct.pack(">I", len(data)) + kind + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))


def png(width=2, height=2, *, raw=None, extra=b"", compressed=None):
    if raw is None:
        raw = (b"\x00" + b"\x7f" * width * 3) * height
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + extra + chunk(b"IDAT", zlib.compress(raw) if compressed is None else compressed)
            + chunk(b"IEND", b""))


def capture(platform="www"):
    return dict(repository=vp.REPOSITORY, platform=platform, source_sha=SHA,
                version="0.1.5", run_id=10, run_attempt=1, job_id=11, pr=566,
                runner="github-hosted-standard", runner_image="ubuntu-24.04-20261202",
                runtime="chromium" if platform == "www" else "android-emulator",
                runtime_version="156.0" if platform == "www" else "37.0",
                data_profile="synthetic-offline", created_at="2026-12-02T19:00:00Z")


def source(platform="www"):
    value = dict.fromkeys(vp.SOURCE_FIELDS)
    value.update(kind="web-checkout" if platform == "www" else "android-compile-only",
                 repository=vp.REPOSITORY, platform=platform, source_sha=SHA,
                 build_sha=SHA, workflow_sha=WORKFLOW, input_sha256=HASH, version="0.1.5",
                 run_id=10, run_attempt=1, job_id=11, pr=566)
    if platform == "android":
        value.update(abi="arm64-v8a", package_id=vp.PACKAGE, version_code=1004,
                     package_size=len(APK), package_sha256=digest(APK),
                     certificate_sha256="d" * 64)
    return value


def release_metadata():
    req = registry.release_identity("566", SHA, WORKFLOW, "0.1.5", "Pre-release", "6")
    return dict(schema_version=1, state="PUBLISHED", repository=vp.REPOSITORY,
                release_operation_id=registry.release_operation_id(req, 1004),
                version_code=1004, version_name="0.1.5", source_pr=566,
                sequence=6, channel="Pre-release", release_tag=req["release_tag"],
                release_id=15, asset_id=16, asset_name=registry.apk_name(req),
                asset_size=len(APK), signed_apk_sha256=digest(APK),
                unsigned_apk_sha256=HASH, certificate_sha256=registry.CERTIFICATE,
                package_id=vp.PACKAGE, abi="arm64-v8a", source_sha=SHA, workflow_sha=WORKFLOW,
                build_fingerprint=HASH, provenance_sha256=HASH, provenance_asset_id=17,
                checksum_asset_id=18, checksum_sha256=HASH, checksum_size=64,
                provenance_size=128, run_id=5, run_attempt=1, job_id=6, artifact_id=7)


class VisualPreviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "bundle"
        self.root.mkdir()
        self.apk = Path(self.temp.name) / "worker.apk"
        self.apk.write_bytes(APK)
        self.capture = capture()
        self.source = source()
        self.data = png()
        self.name = vp.png_name("dashboard", "dark", 2, 2)
        self.image = dict(scenario="dashboard", theme="dark", width=2, height=2,
                          path=self.name, size=len(self.data), sha256=digest(self.data))
        self.manifest = dict(schema=1, status="captured", source=self.source,
                             capture=self.capture, artifact_name=vp.artifact_name(self.capture),
                             created_at="2026-12-02T19:00:00Z",
                             expires_at="2026-12-09T19:00:00Z", retention_days=7,
                             images=[self.image])
        (self.root / self.name).write_bytes(self.data)
        self.write()

    def write(self, value=None):
        (self.root / "manifest.json").write_text(json.dumps(self.manifest if value is None else value),
                                                 encoding="utf-8")

    def verify(self, **overrides):
        args = dict(capture=self.capture, source=self.source, now=NOW)
        args.update(overrides)
        return vp.validate_manifest(self.root, **args)

    def test_www_bundle_and_deterministic_checksum(self):
        value, sums = self.verify()
        self.assertEqual(value, self.manifest)
        self.assertEqual(sums, f"{digest(self.data)}  {self.name}\n"
                         f"{digest((self.root / 'manifest.json').read_bytes())}  manifest.json\n")
        self.assertEqual(self.verify()[1], sums)

    def test_compile_only_exact_same_job(self):
        cap, src = capture("android"), source("android")
        self.assertEqual(vp.qualify_source(cap, src, apk_path=self.apk), "READY")
        self.manifest.update(capture=cap, source=src, artifact_name=vp.artifact_name(cap))
        self.write()
        self.assertEqual(self.verify(capture=cap, source=src, apk_path=self.apk)[0], self.manifest)

    def test_downloaded_preview_requires_independent_pin_without_apk(self):
        cap, src = capture("android"), source("android")
        self.manifest.update(capture=cap, source=src, artifact_name=vp.artifact_name(cap))
        self.write()
        pin = digest((self.root / "manifest.json").read_bytes())
        self.apk.unlink()
        self.assertEqual(vp.validate_downloaded_preview(
            self.root, capture=cap, source=src, now=NOW,
            expected_manifest_sha256=pin)[0], self.manifest)
        for bad in (None, HASH, "short"):
            with self.subTest(bad=bad):
                with self.assertRaises(vp.PreviewError):
                    vp.validate_downloaded_preview(self.root, capture=cap, source=src,
                                                   now=NOW, expected_manifest_sha256=bad)
        # Replacing both screenshot and its self-reported digest cannot
        # bypass the external receipt even when the new bundle is well formed.
        new_png = png(raw=(b"\x00" + b"\x01" * 6) * 2)
        (self.root / self.name).write_bytes(new_png)
        self.image.update(size=len(new_png), sha256=digest(new_png))
        self.write()
        with self.assertRaises(vp.PreviewError):
            vp.validate_downloaded_preview(self.root, capture=cap, source=src,
                                           now=NOW, expected_manifest_sha256=pin)

    def test_multiple_screens_and_sorted_checksums(self):
        name = vp.png_name("arena", "light", 2, 2)
        (self.root / name).write_bytes(self.data)
        self.manifest["images"].append(dict(self.image, scenario="arena", theme="light", path=name))
        self.write()
        _, sums = self.verify()
        self.assertEqual([line.split("  ")[1] for line in sums.splitlines()],
                         [name, self.name, "manifest.json"])

    def test_release_adapter_validates_existing_registry_contract(self):
        meta = release_metadata()
        with patch.object(vp, "validate_release_metadata", wraps=registry.validate_release_metadata) as validator:
            src = vp.source_from_release(meta)
            validator.assert_called_once_with(meta)
        self.assertEqual(src["release_operation_id"], meta["release_operation_id"])
        self.assertEqual(src["artifact_id"], 7)
        self.assertEqual(src["release_asset_id"], 16)
        self.assertEqual(src["input_sha256"], meta["build_fingerprint"])
        self.assertEqual(vp.qualify_source(capture("android"), src, apk_path=self.apk), "READY")

    def test_release_adapter_rejects_nonpublished_and_wrong_identity(self):
        for key, value in [("state", "SIGNED"), ("asset_id", True), ("abi", "x86_64"),
                           ("certificate_sha256", HASH), ("release_operation_id", HASH)]:
            with self.subTest(key=key):
                meta = release_metadata()
                meta[key] = value
                with self.assertRaises(vp.PreviewError):
                    vp.source_from_release(meta)

    def test_unavailable_never_builds(self):
        cap, src = capture("android"), source("android")
        self.assertEqual(vp.qualify_source(cap, None), "UNAVAILABLE")
        self.assertEqual(vp.qualify_source(cap, src), "UNAVAILABLE")
        self.apk.unlink()
        self.assertEqual(vp.qualify_source(cap, src, apk_path=self.apk), "UNAVAILABLE")
        with self.assertRaises(vp.PreviewError):
            self.verify(source=None)

    def test_no_apk_without_evidence_or_for_www(self):
        for src in (None, self.source):
            with self.subTest(src=src):
                with self.assertRaises(vp.PreviewError):
                    vp.qualify_source(self.capture, src, apk_path=self.apk)

    def test_compile_only_refuses_different_context(self):
        for key, value in [("job_id", 99), ("run_attempt", 2), ("run_id", 99), ("pr", 567),
                           ("source_sha", "f" * 40), ("version", "0.1.6")]:
            with self.subTest(key=key):
                cap, src = capture("android"), source("android")
                cap[key] = value
                with self.assertRaises(vp.PreviewError):
                    vp.qualify_source(cap, src, apk_path=self.apk)

    def test_android_refuses_wrong_or_uploaded_package(self):
        for key, value in [("abi", "x86_64"), ("artifact_id", 1), ("release_asset_id", 2),
                           ("package_id", "wrong"), ("package_sha256", HASH),
                           ("package_size", 1), ("version_code", True),
                           ("certificate_sha256", "invalid"), ("build_sha", WORKFLOW)]:
            with self.subTest(key=key):
                src = source("android")
                src[key] = value
                with self.assertRaises(vp.PreviewError):
                    vp.qualify_source(capture("android"), src, apk_path=self.apk)

    def test_apk_tamper_and_symlink_refused(self):
        self.apk.write_bytes(b"X" * len(APK))
        with self.assertRaises(vp.PreviewError):
            vp.qualify_source(capture("android"), source("android"), apk_path=self.apk)
        target = self.apk.with_name("target.apk")
        self.apk.rename(target)
        self.apk.symlink_to(target)
        with self.assertRaises(vp.PreviewError):
            vp.qualify_source(capture("android"), source("android"), apk_path=self.apk)

    def test_capture_requires_active_platform_and_offline_standard_runner(self):
        for key, value in [("platform", "windows"), ("platform", "macos"), ("platform", "linux"),
                           ("platform", "ios"), ("data_profile", "production"),
                           ("runner", "self-hosted"), ("runtime_version", "latest"),
                           ("runner_image", "unknown"), ("job_id", True), ("extra", "secret")]:
            with self.subTest(key=key, value=value):
                cap = capture()
                cap[key] = value
                with self.assertRaises(vp.PreviewError):
                    vp.qualify_source(cap, None)

    def test_source_must_match_independent_evidence(self):
        for key, value in [("input_sha256", "d" * 64), ("workflow_sha", "d" * 40),
                           ("source_sha", "d" * 40), ("run_id", 20)]:
            with self.subTest(key=key):
                m = copy.deepcopy(self.manifest)
                m["source"][key] = value
                self.write(m)
                with self.assertRaises(vp.PreviewError):
                    self.verify()

    def test_manifest_strict_schema_and_status(self):
        for key, value in [("schema", True), ("schema", 2), ("status", "unavailable"),
                           ("images", []), ("images", [self.image] * 13), ("secret", "x"),
                           ("source", None), ("capture", {}), ("artifact_name", "other")]:
            with self.subTest(key=key):
                m = dict(self.manifest, **{key: value})
                self.write(m)
                with self.assertRaises(vp.PreviewError):
                    self.verify()

    def test_json_duplicate_nonfinite_invalid_and_oversize(self):
        for data in (b'{"schema":1,"schema":1}', b'{"value":NaN}', b'\xff', b'{',
                     b' ' * (vp.MAX_MANIFEST + 1), b'[' * 2000 + b']' * 2000):
            with self.subTest(size=len(data)):
                with self.assertRaises(vp.PreviewError):
                    vp.load_manifest(data)

    def test_retention_rejects_expired_future_and_non_utc(self):
        for updates in (dict(retention_days=8), dict(retention_days=True),
                        dict(expires_at="2026-12-10T19:00:00Z"),
                        dict(created_at="2026-12-02T19:00:00+00:00"),
                        dict(created_at="2026-12-03T19:00:00Z", expires_at="2026-12-10T19:00:00Z"),
                        dict(created_at="2026-02-30T19:00:00Z"),
                        dict(created_at="2026-12-02T19:30:00Z", expires_at="2026-12-09T19:30:00Z")):
            with self.subTest(updates=updates):
                self.write(dict(self.manifest, **updates))
                with self.assertRaises(vp.PreviewError):
                    self.verify()
        self.write()
        with self.assertRaises(vp.PreviewError):
            self.verify(now=datetime(2026, 12, 9, 19, tzinfo=timezone.utc))
        with self.assertRaises(vp.PreviewError):
            self.verify(now=datetime(2026, 12, 2, 20))

    def test_path_traversal_wrong_names_and_duplicates(self):
        for path in ("../outside.png", "/tmp/file.png", "a\\b.png", "a.png", "manifest.json"):
            with self.subTest(path=path):
                self.write(dict(self.manifest, images=[dict(self.image, path=path)]))
                with self.assertRaises(vp.PreviewError):
                    self.verify()
        self.write(dict(self.manifest, images=[self.image, self.image]))
        with self.assertRaises(vp.PreviewError):
            self.verify()

    def test_name_and_dimensions_are_bounded(self):
        for args in (("bad/../path", "dark", 2, 2), ("screen", "dark", True, 2),
                     ("screen", "dark", 5000, 2), ("screen", "unknown", 2, 2),
                     ("screen", "dark", 0, 2)):
            with self.subTest(args=args):
                with self.assertRaises(vp.PreviewError):
                    vp.png_name(*args)

    def test_image_hash_and_size_mismatch(self):
        for updates in (dict(sha256=HASH), dict(size=len(self.data)+1)):
            with self.subTest(updates=updates):
                self.write(dict(self.manifest, images=[dict(self.image, **updates)]))
                with self.assertRaises(vp.PreviewError):
                    self.verify()

    def test_image_missing_symlink_hardlink_fifo_and_extra_files(self):
        target = self.root / self.name
        target.unlink()
        with self.assertRaises(vp.PreviewError):
            self.verify()
        target.symlink_to(self.apk)
        with self.assertRaises(vp.PreviewError):
            self.verify()
        target.unlink()
        os.link(self.apk, target)
        with self.assertRaises(vp.PreviewError):
            self.verify()
        target.unlink()
        os.mkfifo(target)
        with self.assertRaises(vp.PreviewError):
            self.verify()
        target.unlink()
        target.write_bytes(self.data)
        (self.root / "unexpected.txt").write_text("extra")
        with self.assertRaises(vp.PreviewError):
            self.verify()

    def test_manifest_symlink_and_root_symlink(self):
        original = self.root / "manifest.json"
        moved = self.root.parent / "outside.json"
        original.rename(moved)
        original.symlink_to(moved)
        with self.assertRaises(vp.PreviewError):
            self.verify()
        original.unlink()
        moved.rename(original)
        link = self.root.parent / "link"
        link.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(vp.PreviewError):
            vp.validate_manifest(link, capture=self.capture, source=self.source, now=NOW)

    def test_png_not_just_header_or_hash(self):
        for data in (b"not png", self.data[:-1], self.data + b"trailing",
                     png(raw=b"\x00"), png(raw=b"\x05" + b"\0" * 13),
                     png(compressed=b"invalid zlib"), png(compressed=zlib.compress(b"\0" * 100)),
                     png(extra=chunk(b"tEXt", b"private")),
                     png(extra=chunk(b"iTXt", b"private")),
                     png(width=4096, height=4096, raw=b"\0")):
            with self.subTest(data=data[:30]):
                with self.assertRaises(vp.PreviewError):
                    vp.png_dimensions(data)
        corrupt = bytearray(self.data)
        corrupt[-1] ^= 1
        with self.assertRaises(vp.PreviewError):
            vp.png_dimensions(bytes(corrupt))

    def test_png_dimension_mismatch_and_total_limit(self):
        data = png(width=3, height=2)
        (self.root / self.name).write_bytes(data)
        self.write(dict(self.manifest, images=[dict(self.image, size=len(data), sha256=digest(data))]))
        with self.assertRaises(vp.PreviewError):
            self.verify()
        (self.root / self.name).write_bytes(self.data)
        self.write()
        with patch.object(vp, "MAX_TOTAL", len(self.data)-1):
            with self.assertRaises(vp.PreviewError):
                self.verify()


if __name__ == "__main__":
    unittest.main()
