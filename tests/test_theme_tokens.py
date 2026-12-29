"""Contract for Issue #749 (EPIC #756): design tokens and light/dark mode.

The panel reads every surface, text and accent colour from
``web/css/theme-tokens.css``. Dark is the default; light follows
``prefers-color-scheme`` unless ``web/js/theme.js`` stored an explicit choice
in ``html[data-theme]``. Fonts are SIL OFL files served by the panel itself.
"""
import io
import pathlib
import re
import shutil
import subprocess
import unittest

import web_panel_assets


ROOT = pathlib.Path(__file__).resolve().parents[1]
TOKENS = (ROOT / "web/css/theme-tokens.css").read_text(encoding="utf-8")
THEME_JS = (ROOT / "web/js/theme.js").read_text(encoding="utf-8")
FONTS = [f"{family}-{subset}-wght-normal.woff2"
         for family in ("inter", "space-grotesk", "jetbrains-mono")
         for subset in ("latin", "latin-ext")]
PAGES = ("index.html", "remote_workers.html", "graph.html", "users.html")
PAIRS = [(fg, bg) for fg in ("tx", "tx-2", "mu", "ac", "am", "dn", "ok", "ac-fg", "am-fg", "dn-fg")
         for bg in ("bg", "s1", "s2", "s3")] + [
    ("acx", "ac"), ("dn-fg", "dn-bg"), ("am-fg", "am-bg"), ("ac-fg", "ac-bg"),
    ("tx", "ac-ln"), ("tx", "ac-bg"), ("tx", "dn-bg"), ("tx", "am-bg"), ("tx", "ok-bg")]


def _block(selector):
    match = re.search(re.escape(selector) + r"\{([^}]*)\}", TOKENS)
    assert match, selector
    return dict(re.findall(r"--([\w-]+):(#[0-9a-f]{6})", match.group(1)))


def _luminance(value):
    channels = [int(value[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    channels = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def _contrast(a, b):
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


class _Handler:
    def __init__(self):
        self.status = None
        self.headers = {}
        self.wfile = io.BytesIO()

    def send_response(self, code):
        self.status = code

    def send_header(self, name, value):
        self.headers[name] = value

    def end_headers(self):
        pass

    def send_error(self, code):
        self.status = code


class ThemeTokenTests(unittest.TestCase):
    def test_dark_default_and_both_light_paths_define_the_same_tokens(self):
        dark = _block(":root")
        light = _block(':root[data-theme="light"]')
        system_light = re.search(r'@media \(prefers-color-scheme: light\)\{\s*:root:not\(\[data-theme="dark"\]\)\{([^}]*)\}', TOKENS)
        self.assertIsNotNone(system_light)
        self.assertEqual(dict(re.findall(r"--([\w-]+):(#[0-9a-f]{6})", system_light.group(1))), light)
        self.assertEqual(set(light), set(dark))
        self.assertIn("color-scheme:dark", TOKENS)
        self.assertIn("color-scheme:light", TOKENS)

    def test_token_pairs_meet_wcag_aa_in_both_modes(self):
        dark = _block(":root")
        light = {**dark, **_block(':root[data-theme="light"]')}
        for name, tokens in (("dark", dark), ("light", light)):
            for fg, bg in PAIRS:
                with self.subTest(mode=name, fg=fg, bg=bg):
                    self.assertGreaterEqual(_contrast(tokens[fg], tokens[bg]), 4.5)

    def test_pages_load_theme_script_and_tokens_before_panel_css(self):
        for page in PAGES:
            html = (ROOT / page).read_text(encoding="utf-8")
            with self.subTest(page=page):
                script = html.index('<script src="/assets/theme.js"></script>')
                tokens = html.index('<link rel="stylesheet" href="/assets/theme-tokens.css">')
                arena = html.index('<link rel="stylesheet" href="/assets/arena.css">')
                self.assertLess(script, tokens)
                self.assertLess(tokens, arena)

    def test_theme_script_only_accepts_light_dark_or_system(self):
        self.assertIn("var KEY = 'arena-theme';", THEME_JS)
        self.assertIn("mode === 'light' || mode === 'dark'", THEME_JS)
        self.assertIn("root.removeAttribute('data-theme')", THEME_JS)
        self.assertNotRegex(THEME_JS, r"innerHTML|eval\(|fetch\(")

    def test_header_has_brand_mark_and_theme_toggle(self):
        index = (ROOT / "index.html").read_text(encoding="utf-8")
        self.assertIn('<img class="brand-mark" src="/favicon.svg" alt="" width="44" height="44">', index)
        self.assertIn('<h1>Local AI Chess Arena</h1>', index)
        self.assertIn('<button id="theme-toggle" type="button" class="secondary theme-toggle" data-theme-toggle data-icon="eye"><span data-theme-label>', index)
        self.assertLess(index.index('id="theme-toggle"'), index.index('id="logout"'))
        nav = (ROOT / "web/css/navigation.css").read_text(encoding="utf-8")
        self.assertIn(".arena-navigation{position:fixed;left:0;right:0;bottom:0", nav)
        self.assertIn("scroll-padding-bottom", nav)

    def test_theme_toggle_cycles_system_light_dark(self):
        if not shutil.which("node"):
            self.skipTest("Node.js unavailable")
        script = r"""
const fs=require('fs'),vm=require('vm'),assert=require('assert');
const attrs={},store={},listeners={};
const label={textContent:''};
const button={querySelector(sel){assert.strictEqual(sel,'[data-theme-label]');return label},attrs:{},setAttribute(k,v){this.attrs[k]=v},addEventListener(t,f){listeners[t]=f}};
const document={readyState:'complete',documentElement:{setAttribute(k,v){attrs[k]=v},removeAttribute(k){delete attrs[k]}},
  querySelectorAll(sel){assert.strictEqual(sel,'[data-theme-toggle]');return [button]}};
const localStorage={getItem:k=>k in store?store[k]:null,setItem:(k,v)=>{store[k]=String(v)},removeItem:k=>{delete store[k]}};
const window={localStorage};
vm.runInNewContext(fs.readFileSync('web/js/theme.js','utf8'),{document,window});
const seen=[];
for(let i=0;i<4;i++){seen.push([label.textContent,attrs['data-theme']||null,store['arena-theme']||null]);listeners.click();}
assert.deepStrictEqual(seen,[
 ['Motyw: systemowy',null,null],['Motyw: jasny','light','light'],['Motyw: ciemny','dark','dark'],['Motyw: systemowy',null,null]]);
assert.strictEqual(button.attrs['aria-label'],'Motyw: jasny. Zmień na: ciemny');
"""
        result = subprocess.run(["node", "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_fonts_are_self_hosted_ofl_and_served_from_exact_allowlist(self):
        self.assertNotRegex(TOKENS, r"https?://")
        for family in ("inter", "space-grotesk", "jetbrains-mono"):
            licence = (ROOT / f"web/vendor/fonts/OFL-{family}.txt").read_text(encoding="utf-8")
            self.assertIn("SIL Open Font License, Version 1.1", licence)
        for name in FONTS:
            with self.subTest(font=name):
                self.assertIn(f"url(/assets/fonts/{name})", TOKENS)
                handler = _Handler()
                web_panel_assets.send_panel_asset(handler, ROOT, f"/assets/fonts/{name}")
                self.assertEqual(handler.status, 200)
                self.assertEqual(handler.headers["Content-Type"], "font/woff2")
                self.assertEqual(handler.wfile.getvalue()[:4], b"wOF2")
        page = _Handler()
        web_panel_assets.send_html_file(page, ROOT, "graph.html")
        self.assertIn("font-src 'self'", page.headers["Content-Security-Policy"])
        handler = _Handler()
        web_panel_assets.send_panel_asset(handler, ROOT, "/assets/fonts/../../server.py")
        self.assertEqual(handler.status, 404)

    def test_panel_css_uses_tokens_for_surfaces_and_text(self):
        arena = (ROOT / "web/css/arena.css").read_text(encoding="utf-8")
        self.assertIn("--arena-bg:var(--bg)", arena)
        self.assertIn("--arena-text:var(--tx)", arena)
        self.assertIn("button{background:var(--ac);border:1px solid var(--ac);color:var(--acx)", arena)
        self.assertNotIn("radial-gradient", arena)
        for path in sorted((ROOT / "web/css").glob("*.css")):
            if path.name in ("theme-tokens.css", "arena-graph.css"):
                continue
            with self.subTest(css=path.name):
                self.assertIn("var(--", path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
