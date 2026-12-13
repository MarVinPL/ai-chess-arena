import contextlib
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from scripts import worker_build_measurements

from scripts.worker_build_measurements import measure_generated_project


class GeneratedMeasurementsTests(unittest.TestCase):
    def test_hashes_actual_bytes_and_gradle_key(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            manifest = root / "app/src/main/AndroidManifest.xml"
            manifest.parent.mkdir(parents=True)
            manifest.write_bytes(b"<manifest/>")
            key = "arena-gradle-modules-v2-Linux-X64-" + "0" * 64
            first = measure_generated_project(root, key)
            icon = root / "pawn.png"
            icon.write_bytes(b"fixture")
            second = measure_generated_project(root, key)
            self.assertNotEqual(first["generated_project"], second["generated_project"])
            self.assertEqual(first["manifest"], second["manifest"])
            manifest.write_bytes(b"<manifest />")
            self.assertNotEqual(first["manifest"], measure_generated_project(root, key)["manifest"])
            self.assertNotEqual(first["gradle_cache_key"], measure_generated_project(root, key[:-1]+"1")["gradle_cache_key"])
            with self.assertRaises(ValueError):
                measure_generated_project(root, "")
            (root / "link").symlink_to(icon)
            with self.assertRaises(ValueError):
                measure_generated_project(root, key)

    def test_v2_and_v3_preserve_digest_domains_and_measurement_shape(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            manifest = root / "app/src/main/AndroidManifest.xml"
            manifest.parent.mkdir(parents=True)
            manifest.write_bytes(b"<manifest/>")
            keys = [f"arena-gradle-modules-v{version}-Linux-X64-" + "a" * 64
                    for version in (2, 3)]
            results = [measure_generated_project(root, key) for key in keys]
            for key, result in zip(keys, results):
                self.assertEqual(set(result), {"generated_project", "manifest", "gradle_cache_key"})
                self.assertEqual(result["gradle_cache_key"], hashlib.sha256(key.encode()).hexdigest())
                self.assertEqual(result, measure_generated_project(root, key))
            self.assertEqual(results[0]["generated_project"], results[1]["generated_project"])
            self.assertEqual(results[0]["manifest"], results[1]["manifest"])
            self.assertNotEqual(results[0]["gradle_cache_key"], results[1]["gradle_cache_key"])

    def test_refuses_unknown_versions_and_malformed_keys(self):
        valid = "arena-gradle-modules-v3-Linux-X64-" + "a" * 64
        invalid = ("", valid.replace("-v3-", "-v4-"),
                   valid.replace("-v3-", "-v03-"),
                   valid[:-1], valid + "a", valid[:-1] + "G", valid.upper(),
                   valid + "\n", valid + "-proof", "proof-" + valid)
        # Do not depend on a generated project: invalid keys must be refused first.
        with TemporaryDirectory() as directory:
            for key in invalid:
                with self.subTest(key=key), self.assertRaisesRegex(ValueError, "Gradle dependency key"):
                    measure_generated_project(Path(directory), key)

    def test_unavailable_measurement_retains_build_fallback(self):
        script = Path(__file__).resolve().parents[1] / "scripts/worker_build_measurements.py"
        with TemporaryDirectory() as directory:
            for key in ("invalid", "arena-gradle-modules-v3-Linux-X64-" + "a" * 64):
                with self.subTest(key=key):
                    run = subprocess.run([sys.executable, "-I", "-B", str(script), key],
                                         cwd=directory, text=True, capture_output=True,
                                         check=True, timeout=10)
                    self.assertEqual(json.loads(run.stdout), {"measurement": "unavailable", "decision": "BUILD"})

    def test_report_contains_requested_key_metadata_outside_materials(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            manifest = root / "app/src/main/AndroidManifest.xml"
            manifest.parent.mkdir(parents=True)
            manifest.write_bytes(b"<manifest/>")
            checkout, tree = "a" * 40, "b" * 40
            for version in (2, 3):
                key = f"arena-gradle-modules-v{version}-Linux-X64-" + "c" * 64
                output = io.StringIO()
                with self.subTest(version=version), \
                        mock.patch.object(worker_build_measurements, "Path", return_value=root), \
                        mock.patch.object(sys, "argv", ["worker_build_measurements.py", key]), \
                        mock.patch.object(worker_build_measurements.subprocess, "check_output",
                                          return_value=f"{checkout}\n{tree}\n"), \
                        mock.patch("scripts.worker_installed_inputs.installed_inputs",
                                   return_value={"npm_dependencies": None}), \
                        contextlib.redirect_stdout(output):
                    worker_build_measurements.main()
                report = json.loads(output.getvalue())
                self.assertEqual(report, {
                    "installed": {"npm_dependencies": None},
                    "checkout_sha": checkout,
                    "source_tree": tree,
                    "materials": measure_generated_project(root, key),
                    "gradle_cache_request": {"schema": f"v{version}", "requested_key": key},
                })
                self.assertEqual(report["materials"]["gradle_cache_key"],
                                 hashlib.sha256(key.encode()).hexdigest())

    def test_missing_key_retains_build_fallback_without_metadata(self):
        script = Path(__file__).resolve().parents[1] / "scripts/worker_build_measurements.py"
        with TemporaryDirectory() as directory:
            run = subprocess.run([sys.executable, "-I", "-B", str(script)],
                                 cwd=directory, text=True, capture_output=True,
                                 check=True, timeout=10)
            self.assertEqual(json.loads(run.stdout), {"measurement": "unavailable", "decision": "BUILD"})
