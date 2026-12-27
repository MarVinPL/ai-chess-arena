"""Issue #754 (EPIC #756): Worker GUI uses the „Nocna arena” tokens.

The Worker page keeps every ID and its logic; only the look changes. Tokens
match the panel set from #749, light follows prefers-color-scheme, and the
fonts are SIL OFL files packed in remote_worker_gui/public/fonts.
"""
from __future__ import annotations

import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
PUBLIC = ROOT / "remote_worker_gui/public"
HTML = (PUBLIC / "index.html").read_text(encoding="utf-8")
CSS = HTML[HTML.index("<style>"):HTML.index("</style>")]


def _vars(block: str) -> dict[str, str]:
    return dict(re.findall(r"(--[a-z0-9-]+):(#[0-9a-f]{3,6})", block))


def _lum(hex_color: str) -> float:
    value = hex_color.lstrip("#")
    if len(value) == 3:
        value = "".join(c * 2 for c in value)
    channels = [int(value[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _contrast(a: str, b: str) -> float:
    hi, lo = sorted((_lum(a), _lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


class WorkerDesignTokenTests(unittest.TestCase):
    def test_dark_and_light_define_the_same_tokens_with_readable_text(self):
        dark = _vars(CSS[CSS.index(":root{"):CSS.index("@media (prefers-color-scheme: light)")])
        light = _vars(CSS[CSS.index("@media (prefers-color-scheme: light)"):])
        for name in ("--bg", "--s1", "--s2", "--s3", "--tx", "--mu", "--ac", "--acx", "--ac-fg", "--am-fg", "--dn-fg", "--ok"):
            self.assertIn(name, dark)
            self.assertIn(name, light)
        for mode, tokens in (("dark", dark), ("light", light)):
            for fg, bg in (("--tx", "--bg"), ("--tx", "--s2"), ("--mu", "--s2"), ("--acx", "--ac"),
                           ("--ac-fg", "--s2"), ("--am-fg", "--s2"), ("--dn-fg", "--s2"), ("--ok", "--s2")):
                with self.subTest(mode=mode, pair=(fg, bg)):
                    self.assertGreaterEqual(_contrast(tokens[fg], tokens[bg]), 4.5)

    def test_only_board_rules_keep_literal_colours(self):
        rules = CSS[CSS.index("@media (prefers-color-scheme: light)"):]
        rules = rules[rules.index("}\n}") + 3:]
        for rule in re.findall(r"[^{}]+\{[^{}]*#[0-9a-fA-F]{3,6}\b[^{}]*\}", rules):
            with self.subTest(rule=rule.strip()[:60]):
                self.assertRegex(rule.strip(), r"^\.worker-(board|square)")
        self.assertIn(".worker-square.light{background:#e8dfce;color:#182335}", CSS)

    def test_fonts_are_packed_ofl_files_without_network(self):
        self.assertNotRegex(CSS, r"https?://")
        for family in ("inter", "space-grotesk"):
            licence = (PUBLIC / f"fonts/OFL-{family}.txt").read_text(encoding="utf-8")
            self.assertIn("SIL Open Font License, Version 1.1", licence)
            for subset in ("latin", "latin-ext"):
                name = f"{family}-{subset}-wght-normal.woff2"
                self.assertIn(f"url(fonts/{name})", CSS)
                self.assertEqual((PUBLIC / "fonts" / name).read_bytes()[:4], b"wOF2")

    def test_header_and_bottom_tabs_keep_ids_and_reach_sections(self):
        for element_id in ('id="version"', 'id="status"', 'id="server"', 'id="pair"', 'id="code"'):
            self.assertEqual(HTML.count(element_id), 1)
        # #809: the Arena knight logo inline (no fetch, no glyph font), same artwork as the panel favicon.
        self.assertIn('<svg class="brand-mark" aria-hidden="true" focusable="false" viewBox="0 0 64 64"><rect width="64" height="64" rx="14" fill="#3fd0bd"/>', HTML)
        links = re.findall(r'<a href="#worker-tab-([a-z]+)" data-tab-link="\1">', HTML)
        self.assertEqual(links, ["connect", "job", "limits", "updates"])
        for tab in links:
            self.assertIn(f'id="worker-tab-{tab}" data-worker-tab="{tab}"', HTML)
        script = HTML[HTML.index("/* #754: bottom tab bar"):]
        self.assertNotRegex(script[:script.index("</script>")], r"innerHTML|eval\(|fetch\(|hidden")


    def test_nothing_shows_under_the_clock_and_the_camera_hole(self):
        self.assertIn("viewport-fit=cover", HTML)
        self.assertIn("padding:calc(var(--pad) + env(safe-area-inset-top))", CSS)
        self.assertIn("html{scroll-padding-top:calc(12px + env(safe-area-inset-top))}", CSS)
        strip = re.search(r"body::before\{([^}]*)\}", CSS).group(1)
        for rule in ("position:fixed", "top:0", "height:env(safe-area-inset-top)", "background:var(--bg)"):
            self.assertIn(rule, strip)
        # A later shorthand would drop the inset again.
        self.assertNotRegex(CSS, r"body\{padding:\d")

    def test_screen_texts_have_no_internal_leftovers(self):
        for stale in ("(#295)", "Raportowanie w tle: wyłączone (nieobsługiwane)", "tokenu przez VPS",
                      "Zablokowane na czas aktualizacji lub uzgodnienia"):
            self.assertNotIn(stale, HTML)

    def test_token_visibility_toggle_only_switches_field_type(self):
        self.assertIn('id="code" type="password"', HTML)
        self.assertIn('<button id="toggleTokenVisibility" type="button" class="secondary" aria-controls="code" aria-pressed="false">Pokaż</button>', HTML)
        script = HTML[HTML.index("/* #755: show or hide the token"):]
        script = script[:script.index("</script>")]
        self.assertIn("field.type=show?'text':'password'", script)
        self.assertIn("['saveToken','forgetToken']", script)
        self.assertNotRegex(script, r"\.value|localStorage|sessionStorage|invoke\(|fetch\(|innerHTML")

    def test_update_gates_and_stop_controls_keep_their_markup(self):
        for element_id in ("updateCandidateDetails", "updateConfirmation", "confirmUpdateStep", "cancelUpdateStep",
                           "installWorkerApk", "downloadWorkerApk", "updateFallback", "myWorkerBoard"):
            self.assertEqual(HTML.count(f'id="{element_id}"'), 1, element_id)
        self.assertIn('<button id="installWorkerApk" type="button" hidden disabled>', HTML)

if __name__ == "__main__":
    unittest.main()
