"""Offline unit tests for the WWW producer; test PNGs are not real captures."""
import copy
import hashlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools import visual_preview as vp
from tools import www_visual_preview as www
from test_visual_preview import NOW, SHA, WORKFLOW, capture, source, png


def ci_fixture():
    env = {
        "PREVIEW_HEAD_SHA": SHA, "GITHUB_WORKFLOW_SHA": SHA,
        "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_RUN_ID": "10",
        "GITHUB_SHA": SHA, "GITHUB_REF": "refs/heads/main", "PREVIEW_SUCCESSOR_WORKFLOW_ID": "43",
        "GITHUB_RUN_ATTEMPT": "1", "GITHUB_REPOSITORY": vp.REPOSITORY,
        "GITHUB_JOB": "browser-e2e", "RUNNER_ENVIRONMENT": "github-hosted",
        "RUNNER_OS": "Linux", "ImageOS": "ubuntu24", "ImageVersion": "20261202.1",
        "GITHUB_WORKFLOW_REF": vp.REPOSITORY + "/" + www.WORKFLOW + "@refs/heads/main",
    }
    event = {"number": 567, "pull_request": {"number": 567,
        "head": {"sha": SHA, "repo": {"full_name": vp.REPOSITORY}},
        "base": {"ref": "main"}}}
    run = {"id": 10, "run_attempt": 1, "head_sha": SHA,
           "event": "workflow_dispatch", "path": www.WORKFLOW, "workflow_id": 43,
           "repository": {"full_name": vp.REPOSITORY}}
    jobs = {"total_count": 1, "jobs": [{"id": 11, "name": www.JOB, "run_id": 10,
        "run_attempt": 1, "head_sha": SHA, "status": "in_progress",
        "labels": ["ubuntu-24.04"], "runner_group_name": "GitHub Actions"}]}
    return env, event, run, jobs


class IdentityTests(unittest.TestCase):
    def test_exact_hosted_job_identity(self):
        c, workflow = www.identity(*ci_fixture())
        self.assertEqual((c["source_sha"], c["job_id"], c["pr"], c["version"]),
                         (SHA, 11, None, "git-" + SHA[:12]))
        self.assertEqual(workflow, SHA)
        self.assertEqual(c["runner_image"], "ubuntu24-20261202.1")

    def test_manual_dispatch_has_no_pr(self):
        env, event, run, jobs = ci_fixture()
        env.update(GITHUB_EVENT_NAME="workflow_dispatch", GITHUB_SHA=SHA)
        run["event"] = "workflow_dispatch"
        c, _ = www.identity(env, {}, run, jobs)
        self.assertIsNone(c["pr"])

    def test_reject_foreign_runner_and_forged_ids(self):
        for key, value in (("RUNNER_ENVIRONMENT", "self-hosted"), ("GITHUB_RUN_ID", "0"),
                           ("GITHUB_RUN_ATTEMPT", "2"), ("PREVIEW_HEAD_SHA", "e"*40),
                           ("GITHUB_WORKFLOW_SHA", "unknown"), ("ImageVersion", "unknown"),
                           ("GITHUB_JOB", "other")):
            with self.subTest(key=key):
                env, event, run, jobs = ci_fixture()
                env[key] = value
                with self.assertRaises(vp.PreviewError):
                    www.identity(env, event, run, jobs)

    def test_reject_untrusted_pr_and_ambiguous_jobs(self):
        env, event, run, jobs = ci_fixture()
        env["GITHUB_EVENT_NAME"] = "pull_request"
        event["pull_request"]["head"]["repo"]["full_name"] = "other/repo"
        with self.assertRaises(vp.PreviewError):
            www.identity(env, event, run, jobs)
        for key, value in (("head_sha", "f"*40), ("run_attempt", 2),
                           ("status", "completed"), ("labels", ["self-hosted"]),
                           ("runner_group_name", "private"), ("id", True)):
            with self.subTest(key=key):
                env, event, run, jobs = ci_fixture()
                jobs["jobs"][0][key] = value
                with self.assertRaises(vp.PreviewError):
                    www.identity(env, event, run, jobs)
        env, event, run, jobs = ci_fixture()
        jobs["jobs"].append(copy.deepcopy(jobs["jobs"][0]))
        jobs["total_count"] = 2
        with self.assertRaises(vp.PreviewError):
            www.identity(env, event, run, jobs)
        jobs["jobs"].pop()
        with self.assertRaises(vp.PreviewError):
            www.identity(env, event, run, jobs)


class SnapshotTests(unittest.TestCase):
    def test_actual_git_bytes_and_missing_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            (root/"index.html").write_text("real UI")
            (root/"web").mkdir()
            (root/"web"/"ui.js").write_text("script")
            subprocess.run(["git","-C",tmp,"add","."], check=True)
            subprocess.run(["git","-C",tmp,"-c","user.name=Test","-c","user.email=test@example.invalid",
                            "commit","-qm","fixture"], check=True)
            sha = www.git(root,"rev-parse","HEAD").decode().strip()
            with patch.object(www, "INPUTS", ("index.html", "web")):
                digest = www.snapshot(root,sha)
                self.assertEqual(digest,www.snapshot(root,sha))
                self.assertEqual(len(digest),64)
                with self.assertRaises(vp.PreviewError):
                    www.snapshot(root,"f"*40)
                (root/"web"/"ui.js").write_text("changed")
                with self.assertRaises(vp.PreviewError):
                    www.snapshot(root,sha)
                (root/"web"/"ui.js").unlink()
                (root/"web"/"ui.js").symlink_to(root/"index.html")
                with self.assertRaises(vp.PreviewError):
                    www.snapshot(root,sha)
            with patch.object(www,"INPUTS",("absent",)):
                with self.assertRaises(vp.PreviewError):
                    www.snapshot(root,sha)


class BundleTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.raw = self.root / "raw"
        self.raw.mkdir()
        self.bundle = self.root / "bundle"
        self.capture = capture()
        self.source = source()
        self.capture["runtime_version"] = "156.0.8078.114"
        (self.raw / "runtime.json").write_text(json.dumps({"version": self.capture["runtime_version"]}))
        # Use tiny synthetic PNGs for packaging unit tests; scenario inventory is still 12.
        self.sizes = patch.object(www, "SIZES", ((8, 6), (4, 9)))
        self.sizes.start()
        self.addCleanup(self.sizes.stop)
        for _, w, h, name in www.expected_images():
            (self.raw / name).write_bytes(png(w, h))

    def test_twelve_complete_images_and_receipt(self):
        name, digest = www.assemble(self.raw,self.bundle,self.capture,self.source,NOW)
        manifest = json.loads((self.bundle/"manifest.json").read_text())
        self.assertEqual(name, vp.artifact_name(self.capture))
        self.assertEqual(digest, hashlib.sha256((self.bundle/"manifest.json").read_bytes()).hexdigest())
        self.assertEqual(len(manifest["images"]),12)
        self.assertEqual(manifest["retention_days"],7)
        self.assertEqual(len(list(self.bundle.iterdir())),14)
        self.assertEqual(len((self.bundle/"SHA256SUMS").read_text().splitlines()),13)
        (self.bundle/"SHA256SUMS").unlink()
        vp.validate_downloaded_preview(self.bundle, capture=self.capture, source=self.source,
                                       now=NOW,expected_manifest_sha256=digest)

    def test_missing_and_extra_file_fail_before_bundle(self):
        name = www.expected_images()[0][3]
        (self.raw/name).unlink()
        with self.assertRaises(vp.PreviewError):
            www.assemble(self.raw,self.bundle,self.capture,self.source,NOW)
        self.assertFalse(self.bundle.exists())
        (self.raw/name).write_bytes(png(8,6))
        (self.raw/"unexpected.txt").write_text("not approved")
        with self.assertRaises(vp.PreviewError):
            www.assemble(self.raw,self.bundle,self.capture,self.source,NOW)
        self.assertFalse(self.bundle.exists())

    def test_wrong_dimensions_and_runtime_fail(self):
        (self.raw/"runtime.json").write_text('{"version":"158.0.0.0"}')
        with self.assertRaises(vp.PreviewError):
            www.assemble(self.raw,self.bundle,self.capture,self.source,NOW)
        (self.raw/"runtime.json").write_text(json.dumps({"version": self.capture["runtime_version"]}))
        (self.raw/www.expected_images()[0][3]).write_bytes(png(2,2))
        with self.assertRaises(vp.PreviewError):
            www.assemble(self.raw,self.bundle,self.capture,self.source,NOW)


if __name__ == "__main__":
    unittest.main()
