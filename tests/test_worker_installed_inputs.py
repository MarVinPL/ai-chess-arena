from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts.worker_installed_inputs import tree_digest


class InstalledInputsTests(unittest.TestCase):
    def test_digest_tracks_contents_modes_and_link_destinations(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            binary = root / "binary"
            binary.write_bytes(b"one")
            before = tree_digest(root)
            binary.write_bytes(b"two")
            self.assertNotEqual(before, tree_digest(root))
            before = tree_digest(root)
            binary.chmod(0o755)
            self.assertNotEqual(before, tree_digest(root))
            (root / "alias").symlink_to("binary")
            before = tree_digest(root)
            (root / "alias").unlink()
            self.assertNotEqual(before, tree_digest(root))
            (root / "external").symlink_to(root.parent)
            with self.assertRaises(ValueError):
                tree_digest(root)

    def test_empty_or_missing_installation_is_unknown(self):
        with TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):
                tree_digest(Path(directory))
            with self.assertRaises(OSError):
                tree_digest(Path(directory) / "missing")
