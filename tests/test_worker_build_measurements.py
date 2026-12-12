from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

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
