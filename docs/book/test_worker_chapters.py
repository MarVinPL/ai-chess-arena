import json
from pathlib import Path
import unittest
import impact

ROOT = Path(__file__).parent
POLICY = impact.load_map((ROOT / "impact-map.json").read_text())
PLATFORMS = {"workery-android.md", "workery-windows.md", "workery-linux.md", "workery-macos.md"}


class WorkerChapterTests(unittest.TestCase):
    def test_platform_selectivity(self):
        for path, page in (
            ("remote_worker_gui/src-tauri/src/android_native_executor.rs", "workery-android.md"),
            ("remote_worker_gui/android/WorkerCredentialVault.kt", "workery-android.md"),
            ("remote_worker_gui/src-tauri/icons/icon.ico", "workery-windows.md"),
            ("remote_worker_gui/src-tauri/gen/windows/future.rs", "workery-windows.md"),
            ("remote_worker_gui/src-tauri/icons/128x128.png", "workery-linux.md"),
            ("remote_worker_gui/src-tauri/gen/linux/future.rs", "workery-linux.md"),
            ("remote_worker_gui/src-tauri/icons/icon.icns", "workery-macos.md"),
            ("remote_worker_gui/src-tauri/gen/macos/future.rs", "workery-macos.md"),
        ):
            with self.subTest(path=path):
                chapters, known = impact.classify(path, POLICY)
                self.assertTrue(known)
                self.assertEqual(chapters & PLATFORMS, {page})
                self.assertIn("workery.md", chapters)

    def test_common_contracts(self):
        for path, required in (
            ("remote_worker_gui/src-tauri/Cargo.toml", {"workery.md", "workery-wspolne.md", "workery-platformy.md", "ci-cd.md"}),
            ("tournament_checkpoint.py", {"workery-recovery.md", "architektura.md", "modele-turnieje.md"}),
            ("worker_telemetry.py", {"workery.md", "workery-telemetria.md"}),
            (".github/workflows/worker-multiplatform.yml", {"workery-platformy.md", "ci-cd.md"}),
        ):
            with self.subTest(path=path):
                chapters, _ = impact.classify(path, POLICY)
                self.assertTrue(required <= chapters)
                self.assertFalse(chapters & PLATFORMS)

    def test_platform_rename_requires_both(self):
        result = impact.analyze([("R90", ("remote_worker_gui/src-tauri/icons/icon.ico", "remote_worker_gui/src-tauri/icons/icon.icns"))], POLICY, POLICY, "", {"workery.md"})
        self.assertFalse(result["passed"])
        self.assertEqual(set(result["missing"]), {"workery-windows.md", "workery-macos.md"})

    def test_new_platform_change_not_satisfied_by_index_only(self):
        changes = [("M", ("remote_worker_gui/src-tauri/icons/icon.ico",))]
        self.assertFalse(impact.analyze(changes, POLICY, POLICY, "", {"workery.md"})["passed"])
        self.assertTrue(impact.analyze(changes, POLICY, POLICY, "", {"workery.md", "workery-windows.md"})["passed"])

    def test_new_chapters_are_public_and_nested(self):
        proposal = json.loads((ROOT / "worker-docs-impact-proposal.json").read_text())
        scope = json.loads((ROOT / "public-scope.json").read_text())
        summary = (ROOT / "src/SUMMARY.md").read_text()
        parent = (ROOT / "src/workery.md").read_text()
        self.assertEqual(len(proposal["public_pages"]), 9)
        for page in proposal["public_pages"]:
            name = page["file"]
            self.assertIn(name, scope["files"])
            self.assertIn("    - [" + page["title"] + "](./" + name + ")", summary)
            self.assertIn("](" + name + ")", parent)
            self.assertTrue((ROOT / "src" / name).is_file())
        self.assertIn("## Aplikacja i kontrakt", parent)
        self.assertIn("## Telemetria i platformy", parent)


if __name__ == "__main__":
    unittest.main()
