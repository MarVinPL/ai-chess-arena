"""Offline regressions for Rust CI's APT planner; never runs real sudo."""
import importlib.util
import pathlib
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("rust_ci_apt", ROOT / "scripts/rust_ci_apt.py")
apt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(apt)


class AptPlanTests(unittest.TestCase):
    def test_only_missing_and_newer(self):
        versions = dict(zip(apt.PACKAGES, [None, "1.0", "2.0", "3.0", "1:1.0"]))
        candidates = dict(zip(apt.PACKAGES, ["1.0", "1.1", "2.0", "2.0", "1:1.1"]))
        with patch.object(apt, "installed", side_effect=versions.__getitem__), \
             patch.object(apt, "candidate", side_effect=candidates.__getitem__):
            self.assertEqual(apt.plan(), [
                apt.PACKAGES[0]+"=1.0", apt.PACKAGES[1]+"=1.1",
                apt.PACKAGES[4]+"=1:1.1",
            ])

    def test_debian_version_order(self):
        self.assertTrue(apt.is_newer("1:1.0", "9.0"))
        self.assertTrue(apt.is_newer("2.0", "2.0~rc1"))
        self.assertFalse(apt.is_newer("1.0", "1.0"))

    def test_no_candidate_fails_closed(self):
        for output in ("", "  Candidate: (none)\n", "  Candidate: 1.0\n  Candidate: 2.0\n"):
            with patch.object(apt, "run", return_value=subprocess.CompletedProcess(
                [], 0, stdout=output, stderr=""
            )):
                with self.assertRaises(RuntimeError):
                    apt.candidate(apt.PACKAGES[0])

    def test_invalid_version_rejected(self):
        for v in ("-o", "1.0\nfoo", "1.0;command"):
            with self.assertRaises(ValueError):
                apt.valid_version(v)

    def test_missing_and_broken_dpkg_states(self):
        with patch.object(apt, "run", return_value=subprocess.CompletedProcess(
            [], 1, stdout="", stderr="dpkg-query: no packages found matching x"
        )):
            self.assertIsNone(apt.installed("x"))
        with patch.object(apt, "run", return_value=subprocess.CompletedProcess(
            [], 0, stdout="install ok half-configured\t1.0\n", stderr=""
        )):
            with self.assertRaises(RuntimeError):
                apt.installed("x")

    def test_stale_plan_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            p = pathlib.Path(directory) / "plan.json"
            p.write_text("[]")
            with patch.object(apt, "plan", return_value=[apt.PACKAGES[0]+"=1.0"]):
                with self.assertRaises(RuntimeError):
                    apt.require_plan(p)

    def test_no_changes_skip_download_and_install(self):
        import sys
        for phase in ("download", "install"):
            with patch.object(sys, "argv", ["apt", phase, "--plan", "unused"]), \
                 patch.object(apt, "require_plan", return_value=[]), \
                 patch.object(apt, "apt") as invoke:
                apt.main()
                invoke.assert_not_called()

    def test_exact_pins_and_separate_bounded_operations(self):
        import sys
        target = apt.PACKAGES[0]+"=1.0"
        for phase, seconds, mode in (("download", 480, "--download-only"),
                                    ("install", 240, "--no-download")):
            with patch.object(sys, "argv", ["apt", phase, "--plan", "unused"]), \
                 patch.object(apt, "require_plan", return_value=[target]), \
                 patch.object(apt, "apt") as invoke:
                apt.main()
                invoke.assert_called_once_with(seconds, "-y", "--no-remove", mode,
                                               "install", target)

    def test_apt_failure_propagates_and_update_is_strict(self):
        import sys
        with patch.object(sys, "argv", ["apt", "update", "--plan", "unused"]), \
             patch.object(apt, "apt", side_effect=subprocess.CalledProcessError(100, "apt")) as invoke:
            with self.assertRaises(subprocess.CalledProcessError):
                apt.main()
            invoke.assert_called_once_with(180, "-o", "APT::Update::Error-Mode=any", "update")

    def test_timeout_and_retry(self):
        with patch.object(apt, "run") as invoke:
            apt.apt(480, "install", "x")
            args = invoke.call_args.args[0]
            self.assertEqual(args[:6], ["sudo", "-n", "timeout", "--kill-after=15s", "480", "apt-get"])
            self.assertIn("Acquire::Retries=2", args)
            self.assertIn("Acquire::http::Timeout=30", args)
            self.assertIn("Acquire::https::Timeout=30", args)


if __name__ == "__main__":
    unittest.main()
