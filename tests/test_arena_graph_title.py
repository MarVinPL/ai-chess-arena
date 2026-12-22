"""#843: the shared sanitizer of Issue/PR titles for the Arena Graph pipeline."""
import unittest

from tools.arena_graph_title import MAX_TITLE, clean_title

GH = "gh" + "s_"  # split so this file never looks like a committed credential
PEM = "-----BEGIN RSA " + "PRIVATE KEY-----"


class CleanTitle(unittest.TestCase):
    def test_plain_polish_and_markup_text_is_unchanged(self):
        for text in ("Graf EPIC-ów — zażółć gęślą jaźń", "<img src=x onerror=alert(1)>", "ghs_ i github_pat_ w opisie"):
            self.assertEqual(clean_title(text), text)

    def test_result_is_one_printable_line(self):
        self.assertEqual(clean_title("  a\r\n\tb\u2028c\u00a0 d\x00\x1b\u202ee "), "a b c de")

    def test_limit_is_256_characters_with_ellipsis(self):
        self.assertEqual(clean_title("x" * MAX_TITLE), "x" * 256)
        self.assertEqual(clean_title("x" * 257), "x" * 255 + "…")

    def test_github_tokens_are_redacted(self):
        for token in [f"gh{c}_" + "a1" * 18 for c in "pousr"] + [
                "github_" + "pat_" + "A1_" * 20, GH + "ab.c-d" * 60]:
            self.assertEqual(clean_title(f"Awaria {token} w CI"), "Awaria [usunięto] w CI")

    def test_token_hidden_by_invisible_characters_or_the_limit_is_redacted(self):
        self.assertEqual(clean_title(GH + "a" * 10 + "\u200b" + "a" * 26), "[usunięto]")
        self.assertNotIn(GH, clean_title("x" * 240 + " " + GH + "a" * 36))

    def test_private_key_is_redacted_to_the_end(self):
        self.assertEqual(clean_title("Klucz " + PEM + "\nMIIEow"), "Klucz [usunięto]")

    def test_missing_text_gives_none(self):
        for value in (None, 7, ["x"], "", " \n\u200b"):
            self.assertIsNone(clean_title(value))


if __name__ == "__main__":
    unittest.main()
