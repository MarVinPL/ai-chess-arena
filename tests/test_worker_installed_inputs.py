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

    def test_allowed_external_file_contents_contribute_to_digest(self):
        with TemporaryDirectory() as directory:
            root = Path(directory) / "jdk"
            root.mkdir()
            store = root.parent / "truststore"
            store.write_bytes(b"first")
            (root / "cacerts").symlink_to(store)
            with self.assertRaises(ValueError):
                tree_digest(root)
            before = tree_digest(root, external_files={store})
            store.write_bytes(b"second")
            self.assertNotEqual(before, tree_digest(root, external_files={store}))

    def test_relative_project_measures_npm_dependencies(self):
        import os
        from unittest.mock import patch
        from scripts.worker_installed_inputs import installed_inputs

        with TemporaryDirectory(dir=".") as directory:
            project = Path(directory)
            modules = project / "node_modules"
            modules.mkdir()
            (modules / "package.json").write_text("{}")
            env = dict.fromkeys(("ANDROID_HOME", "NDK_HOME", "JAVA_HOME"), str(project.absolute() / "missing"))
            with patch.dict(os.environ, env), patch("scripts.worker_installed_inputs.subprocess.run") as rust:
                rust.return_value.stdout = ""
                self.assertEqual(installed_inputs(project)["npm_dependencies"], tree_digest(modules))

    def test_empty_or_missing_installation_is_unknown(self):
        with TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):
                tree_digest(Path(directory))
            with self.assertRaises(OSError):
                tree_digest(Path(directory) / "missing")

    def test_only_resolved_crates_contribute_to_measurement(self):
        from scripts.worker_cargo_inputs import measure_crates

        with TemporaryDirectory() as directory:
            home = Path(directory)
            crate = home / "registry/src/index/example-1"
            crate.mkdir(parents=True)
            manifest = crate / "Cargo.toml"
            manifest.write_text("[package]")
            package = dict(id="crate", name="example", version="1", manifest_path=str(manifest),
                           source="registry+https://github.com/rust-lang/crates.io-index")
            graph = dict(packages=[dict(id="root", name="worker", version="1"), package], resolve=dict(root="root", nodes=[
                dict(id="root", features=[], dependencies=["crate"]), dict(id="crate", features=[], dependencies=[])]))
            baseline = measure_crates(graph, home)
            self.assertEqual(baseline["packages"], [
                dict(name="example", version="1", id="crate", features=[], dependencies=[],
                     tree_sha256=tree_digest(crate))
            ])
            (crate.parent / "unrelated").write_bytes(b"other cache entry")
            self.assertEqual(measure_crates(graph, home), baseline)
            root_features = graph["resolve"]["nodes"][0]["features"]
            root_features.append("custom")
            self.assertNotEqual(measure_crates(graph, home), baseline)
            root_features.clear()
            manifest.write_text("changed")
            self.assertNotEqual(measure_crates(graph, home), baseline)
            package["source"] = None
            with self.assertRaises(ValueError):
                measure_crates(graph, home)
