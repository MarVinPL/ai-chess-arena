import tempfile
import unittest
from pathlib import Path
import build


class HtmlOutputTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.sha = "a" * 40
        self.timestamp = "2026-12-02 00:38:13+01:00 (Europe/Warsaw)"
        self.page = '<html><main><h1 id="intro">Wprowadzenie</h1><p>' + self.sha + ' ' + self.timestamp + '</p></main></html>'
        for name in ("index.html", "wprowadzenie.html", "print.html"):
            (self.root / name).write_text(self.page, encoding="utf-8")
        (self.root / "searchindex.js").write_text("{}", encoding="utf-8")

    def test_native_print_and_search(self):
        build.validate_output(self.root, self.sha, self.timestamp)
        self.assertEqual((self.root / "print.html").read_text(), self.page)

    def test_missing_print_fails(self):
        (self.root / "print.html").unlink()
        with self.assertRaisesRegex(ValueError, "native print"):
            build.validate_output(self.root, self.sha, self.timestamp)

    def test_missing_chapter_fails(self):
        (self.root / "other.html").write_text('<main><h1 id="other">Inny rozdział</h1></main>')
        with self.assertRaisesRegex(ValueError, "Missing chapter"):
            build.validate_output(self.root, self.sha, self.timestamp)

    def test_missing_sha_fails(self):
        (self.root / "print.html").write_text(self.page.replace(self.sha, "unknown"))
        with self.assertRaisesRegex(ValueError, "source commit"):
            build.validate_output(self.root, self.sha, self.timestamp)

    def test_broken_local_link_fails(self):
        (self.root / "wprowadzenie.html").write_text(self.page.replace("</main>", '<a href="missing.html">Błąd</a></main>'))
        with self.assertRaisesRegex(ValueError, "Missing or escaping"):
            build.validate_output(self.root, self.sha, self.timestamp)

    def test_timestamp_required_in_all_views(self):
        for name in ("index.html", "wprowadzenie.html", "print.html"):
            with self.subTest(page=name):
                target = self.root / name
                target.write_text(self.page.replace(self.timestamp, "unknown"))
                try:
                    with self.assertRaisesRegex(ValueError, "source commit timestamp"):
                        build.validate_output(self.root, self.sha, self.timestamp)
                finally:
                    target.write_text(self.page)

    def test_timestamp_warsaw_winter_and_summer(self):
        self.assertEqual(build.format_commit_timestamp("2026-12-01T23:38:13Z"), self.timestamp)
        self.assertEqual(build.format_commit_timestamp("2026-07-01T23:59:59+00:00"),
                         "2026-07-02 01:59:59+02:00 (Europe/Warsaw)")
        self.assertEqual(build.format_commit_timestamp("2026-12-02T00:38:13+01:00"), self.timestamp)

    def test_timestamp_requires_timezone(self):
        for value in ("2026-12-02", "2026-12-02T00:38:13", "invalid"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                build.format_commit_timestamp(value)

    def test_native_print_no_extra_artifacts(self):
        build.validate_output(self.root, self.sha, self.timestamp)
        self.assertFalse(any(self.root.glob("*.pdf")))


if __name__ == "__main__":
    unittest.main()
