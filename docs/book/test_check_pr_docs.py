import contextlib
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_pr_docs  # noqa: E402

FAILED = {"passed": False, "missing": ["workery.md"], "unclassified": ["new/file.py"]}


def fake_git(*args):
    return b"" if args[0] == "status" else b"a" * 40 + b"\n"


class CheckPrDocsTests(unittest.TestCase):
    def run_main(self, result, body=None):
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as directory:
            argv = []
            if body is not None:
                path = Path(directory) / "body.md"
                path.write_text(body, encoding="utf-8")
                argv = ["--body", str(path)]
            with mock.patch.object(check_pr_docs.impact, "git", fake_git), \
                    mock.patch.object(check_pr_docs.impact, "run_gate", return_value=result), \
                    contextlib.redirect_stdout(out):
                code = check_pr_docs.main(argv)
        return code, out.getvalue()

    def test_failure_prints_lines_to_paste(self):
        code, out = self.run_main(FAILED)
        self.assertEqual(code, 1)
        self.assertIn("Docs-no-impact: workery.md | ", out)
        self.assertIn("Docs-unclassified: new/file.py | ", out)

    def test_pass(self):
        self.assertEqual(self.run_main({"passed": True}), (0, "Dokumentacja: PASS\n"))

    def test_unedited_placeholder_is_rejected(self):
        body = "Docs-no-impact: workery.md | " + check_pr_docs.REASON
        code, out = self.run_main({"passed": True}, body)
        self.assertEqual(code, 1)
        self.assertIn("placeholder", out)


if __name__ == "__main__":
    unittest.main()
