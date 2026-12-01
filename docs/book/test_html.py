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
        self.page = '<html><main><h1 id="intro">Wprowadzenie</h1><p>' + self.sha + '</p></main></html>'
        for name in ("index.html", "wprowadzenie.html", "print.html"):
            (self.root / name).write_text(self.page, encoding="utf-8")
        (self.root / "searchindex.js").write_text("{}", encoding="utf-8")

    def test_native_print_and_search(self):
        build.validate_output(self.root, self.sha)
        self.assertEqual((self.root / "print.html").read_text(), self.page)

    def test_missing_print_fails(self):
        (self.root / "print.html").unlink()
        with self.assertRaisesRegex(ValueError, "native print"):
            build.validate_output(self.root, self.sha)

    def test_missing_chapter_fails(self):
        (self.root / "other.html").write_text('<main><h1 id="other">Inny rozdział</h1></main>')
        with self.assertRaisesRegex(ValueError, "Missing chapter"):
            build.validate_output(self.root, self.sha)

    def test_missing_sha_fails(self):
        (self.root / "print.html").write_text(self.page.replace(self.sha, "unknown"))
        with self.assertRaisesRegex(ValueError, "source commit"):
            build.validate_output(self.root, self.sha)

    def test_broken_local_link_fails(self):
        (self.root / "wprowadzenie.html").write_text(self.page.replace("</main>", '<a href="missing.html">Błąd</a></main>'))
        with self.assertRaisesRegex(ValueError, "Missing or escaping"):
            build.validate_output(self.root, self.sha)

    def test_native_print_no_extra_artifacts(self):
        build.validate_output(self.root, self.sha)
        self.assertFalse(any(self.root.glob("*.pdf")))


if __name__ == "__main__":
    unittest.main()
