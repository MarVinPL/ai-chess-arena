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

    def test_compare_crate_archive_to_installed_files(self):
        import hashlib
        import io
        import tarfile
        from scripts.worker_cargo_inputs import compare_crate_archive

        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "example-1"
            source.mkdir()
            archive = root / "example-1.crate"
            with tarfile.open(archive, "w:gz") as out:
                for name in ("unchanged", "changed", "missing"):
                    entry = tarfile.TarInfo(f"example-1/{name}")
                    entry.size = 3
                    out.addfile(entry, io.BytesIO(b"old"))
            (source / "added").write_bytes(b"new")
            (source / "changed").write_bytes(b"new")
            (source / "unchanged").write_bytes(b"old")
            digest = hashlib.sha256(b"new").hexdigest()
            checksum = hashlib.sha256(archive.read_bytes()).hexdigest()
            self.assertEqual(compare_crate_archive(source, archive, checksum), [
                ["added", "added", digest], ["changed", "modified", digest], ["missing", "missing", None],
            ])
            with self.assertRaisesRegex(ValueError, "checksum"):
                compare_crate_archive(source, archive, "0" * 64)

    def test_comparison_masks_only_confirmed_generated_contents_for_known_archive(self):
        from scripts.worker_cargo_inputs import comparison_digest, TAURI_2_12_7_ARCHIVE, TAURI_GENERATED_OUTPUTS

        with TemporaryDirectory() as directory:
            root = Path(directory)
            path = sorted(TAURI_GENERATED_OUTPUTS)[0]
            generated = root / path
            generated.parent.mkdir(parents=True)
            generated.write_bytes(b"first")
            crate = {"id": "tauri", "features": [], "dependencies": [], "tree_sha256": ""}
            measurement = {"root": ["worker", "1", [], ["tauri"]], "packages": [crate]}

            def compare(checksum=TAURI_2_12_7_ARCHIVE, status="added"):
                return comparison_digest(measurement, "tauri", root, checksum, [[path, status, ""]])

            before = compare()
            unknown = compare(checksum="another archive")
            packaged = compare(status="modified")
            generated.write_bytes(b"second")
            self.assertEqual(compare(), before)
            self.assertNotEqual(compare(checksum="another archive"), unknown)
            self.assertNotEqual(compare(status="modified"), packaged)
            generated.chmod(0o700)
            self.assertNotEqual(compare(), before)
            after_mode = compare()
            (root / "unexpected").write_bytes(b"new")
            self.assertNotEqual(compare(), after_mode)
