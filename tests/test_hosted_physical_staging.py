"""Source-level tests for #631 physical staging qualification (no mounts, no network)."""
import io
import json
from pathlib import Path
import stat
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import hosted_physical_staging as hps  # noqa: E402
import hosted_disk_admission as hda  # noqa: E402
import static_staging_controller as ctl  # noqa: E402

SHA = "a" * 40
ENV = {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted", "RUNNER_OS": "Linux",
       "RUNNER_ARCH": "X64", "ImageOS": "ubuntu24", "GITHUB_REPOSITORY": hps.REPOSITORY,
       "GITHUB_EVENT_NAME": "pull_request", "GITHUB_RUN_ID": "123", "GITHUB_RUN_ATTEMPT": "1",
       "ImageVersion": "20261214.1.0"}


class ContextTests(unittest.TestCase):
    def test_accepts_hosted_ubuntu24(self):
        ctx = hps.verify_context(ENV, SHA, "x86_64")
        self.assertEqual(ctx["image_version"], "20261214.1.0")

    def test_refuses_drift(self):
        for key, value in (("RUNNER_ENVIRONMENT", "self-hosted"), ("ImageOS", "ubuntu22"),
                           ("GITHUB_EVENT_NAME", "push"), ("GITHUB_RUN_ATTEMPT", "0"),
                           ("ImageVersion", "bad version"), ("GITHUB_REPOSITORY", "x/y")):
            with self.subTest(key=key):
                with self.assertRaises(ctl.Refused):
                    hps.verify_context({**ENV, key: value}, SHA, "x86_64")
        with self.assertRaises(ctl.Refused):
            hps.verify_context(ENV, SHA, "aarch64")
        with self.assertRaises(ctl.Refused):
            hps.verify_context(ENV, "nope", "x86_64")


class AdmissionTests(unittest.TestCase):
    def test_limits_unchanged(self):
        self.assertEqual((ctl.RESERVE, ctl.BOOTSTRAP, ctl.SNAPSHOT), (10**10, 16 * 10**9, 10**9))
        self.assertEqual((hps.POOL_BYTES, hps.POOL_INODES), (6_000_000_000, 65_000))
        self.assertEqual(hda.QUALIFIED_PROFILES, {"20261129.29.1": {"setup": {"sdk": (6_000_000_000, 65_000)}, "bootstrap": {"sdk": (6_000_000_000, 65_000)}}})

    def test_rule(self):
        need = max(ctl.BOOTSTRAP, ctl.RESERVE + hps.POOL_BYTES + hps.EVIDENCE_BYTES
                   + hps.PROBE_BYTES)
        self.assertGreater(need, ctl.BOOTSTRAP)
        self.assertEqual(hps.admit_host(need, 1000)["required_bytes"], need)
        with self.assertRaises(ctl.Refused):
            hps.admit_host(need - 1, 1000)
        with self.assertRaises(ctl.Refused):
            hps.admit_host(need, hps.HOST_INODES)
        with self.assertRaises(ctl.Refused):
            hps.admit_host(float(need), 1000)

    def test_model_peak_fits_pool(self):
        pins = ctl.pins()
        self.assertEqual(len(pins), 16)
        entries = sum(p.entries for p in pins) + ctl.AUX_ENTRIES
        self.assertLess(entries, hps.POOL_INODES)
        retained = sum(p.regular_alloc_4096 for p in pins)
        self.assertLess(retained + pins[0].archive_bytes, hps.POOL_BYTES)


class MountTests(unittest.TestCase):
    TEXT = ("22 1 8:1 / / rw,relatime shared:1 - ext4 /dev/root rw\n"
            "40 22 7:3 / /tmp/run/pool rw,nosuid,nodev,noexec - ext4 /dev/loop3 rw\n"
            "41 22 8:17 / /mnt rw - ext4 /dev/sdb1 rw\n")

    def test_longest_mount_wins(self):
        rows = hps.parse_mountinfo(self.TEXT)
        self.assertEqual(hps.mount_of("/tmp/run/pool/a/b", rows)["dev"], "7:3")
        self.assertEqual(hps.mount_of("/tmp/run/poolx", rows)["dev"], "8:1")
        self.assertEqual(hps.mount_of("/mnt", rows)["fstype"], "ext4")

    def test_unknown_mountinfo_refused(self):
        with self.assertRaises(ctl.Refused):
            hps.parse_mountinfo("garbage line\n")
        with self.assertRaises(ctl.Refused):
            hps.parse_mountinfo("")


class ExtractTests(unittest.TestCase):
    def zip_with(self, members):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            for name, data, mode in members:
                info = zipfile.ZipInfo(name)
                info.external_attr = mode << 16
                zf.writestr(info, data)
        return buf

    def test_zip_tree_and_counts(self):
        archive = self.zip_with([("top/", b"", stat.S_IFDIR | 0o755),
                                 ("top/a.txt", b"hello", stat.S_IFREG | 0o644),
                                 ("top/bin/run", b"#!", stat.S_IFREG | 0o755),
                                 ("top/link", b"a.txt", stat.S_IFLNK | 0o777)])
        with tempfile.TemporaryDirectory() as tmp:
            seen = []
            hps.extract_zip(archive, Path(tmp), seen.append)
            counts, logical, _ = hps.tree_counts(tmp, False)
            self.assertEqual(counts, {"dir": 2, "file": 2, "symlink": 1})
            self.assertEqual(logical, 7)
            self.assertTrue(seen)
            self.assertEqual(Path(tmp, "top/link").readlink(), Path("a.txt"))

    def test_zip_refuses_escape(self):
        for members in ([("../evil", b"x", stat.S_IFREG | 0o644)],
                        [("/abs", b"x", stat.S_IFREG | 0o644)],
                        [("a/l", b"../../x", stat.S_IFLNK | 0o777)],
                        [("a/l", b"/etc", stat.S_IFLNK | 0o777)]):
            with self.subTest(members=members[0][0]):
                with tempfile.TemporaryDirectory() as tmp:
                    with self.assertRaises(ctl.Refused):
                        hps.extract_zip(self.zip_with(members), Path(tmp), lambda p: None)

    def test_compare_tree(self):
        pin = ctl.pins()[-1]  # ninja: one file
        ok = hps.compare_tree(pin, {"dir": 0, "file": 1, "symlink": 0}, pin.logical_bytes)
        self.assertTrue(ok["counts_match"] and ok["logical_match"])
        bad = hps.compare_tree(pin, {"dir": 1, "file": 1, "symlink": 0}, pin.logical_bytes)
        self.assertFalse(bad["counts_match"])


class VerdictTests(unittest.TestCase):
    def good(self):
        return {"admission": {"admitted": True},
                "pool": {"total_bytes": hps.POOL_BYTES - 10**8, "total_inodes": 65536},
                "staging": {"items": [{"counts_match": True, "logical_match": True}] * 16},
                "probes": {"pass": True}, "cleanup": {"errors": [], "host_restored": True}}

    def test_pass(self):
        self.assertEqual(hps.verdict(self.good()), ("PHYSICAL_EVIDENCE_PASS", []))

    def test_each_gap_is_no_go(self):
        for mutate in (lambda r: r["admission"].update(admitted=False),
                       lambda r: r["pool"].update(total_bytes=hps.POOL_BYTES + 1),
                       lambda r: r["staging"].update(items=r["staging"]["items"][:15]),
                       lambda r: r["staging"]["items"].__setitem__(0, {"counts_match": False}),
                       lambda r: r["probes"].update({"pass": False}),
                       lambda r: r["cleanup"].update(errors=["umount"]),
                       lambda r: r["cleanup"].update(host_restored=False),
                       lambda r: r.update(error="boom"),
                       lambda r: r.pop("probes")):
            report = self.good()
            report["staging"]["items"] = list(report["staging"]["items"])
            mutate(report)
            self.assertEqual(hps.verdict(report)[0], "NO-GO")

    def test_report_lines_roundtrip(self):
        report = {"contract": hps.CONTRACT, "blob": "x" * 20000}
        lines = list(hps.report_lines(report))
        self.assertTrue(lines[0].startswith("STAGING_QUALIFICATION_BEGIN"))
        raw = "".join(line.split(" ", 2)[2] for line in lines[1:-1])
        self.assertEqual(json.loads(raw), report)
        digest = hps.canonical(report)[1]
        self.assertIn(digest, lines[-1])
        self.assertEqual(hps.canonical({**report, "report_sha256": "z"})[1], digest)


try:
    import yaml
except ImportError:  # hosted system Python may lack PyYAML; full suite has it
    yaml = None


@unittest.skipIf(yaml is None, "PyYAML unavailable")
class WorkflowTests(unittest.TestCase):
    def test_workflow_scope(self):
        wf = yaml.safe_load((ROOT / ".github/workflows/android-staging-qualification.yml").read_text())
        self.assertEqual(wf["permissions"], {"contents": "read"})
        on = wf[True] if True in wf else wf["on"]
        self.assertEqual(set(on), {"pull_request", "workflow_dispatch"})
        job = wf["jobs"]["qualify"]
        self.assertEqual(job["runs-on"], "ubuntu-24.04")
        self.assertIn("github.event.pull_request.head.repo.full_name == github.repository", job["if"])
        text = json.dumps(job)
        self.assertIn("hosted_physical_staging.py", text)
        self.assertNotIn("secrets.", text)


if __name__ == "__main__":
    unittest.main()
