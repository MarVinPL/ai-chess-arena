"""Browser tab icon of the web panel: every page links it, the server serves it without a session.

The icon is the panel's brand mark (knight on the accent colour). It must show on the login
page too, so it is served before the session gate, from an exact allowlist of fixed files.
"""
import os
import struct
import threading
import unittest
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from http.server import ThreadingHTTPServer
from pathlib import Path

import server
import web_panel_assets

ROOT = Path(__file__).resolve().parents[1]
PAGES = ("index.html", "login.html", "graph.html", "remote_workers.html", "users.html")
LINKS = (
    '<link rel="icon" href="/favicon.ico" sizes="48x48">',
    '<link rel="icon" href="/favicon.svg" type="image/svg+xml">',
    '<link rel="apple-touch-icon" href="/apple-touch-icon.png">',
)
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def png_size(data):
    assert data[:8] == PNG_MAGIC
    return struct.unpack(">II", data[16:24])


class FaviconFiles(unittest.TestCase):
    def test_every_page_links_all_icons_inside_head(self):
        for page in PAGES:
            html = (ROOT / page).read_text(encoding="utf-8")
            head = html.split("</head>", 1)[0]
            for link in LINKS:
                self.assertEqual(head.count(link), 1, f"{page}: {link}")

    def test_svg_is_self_contained(self):
        raw = (ROOT / "web/icons/favicon.svg").read_text(encoding="utf-8")
        root = ET.fromstring(raw)
        self.assertEqual(root.tag, "{http://www.w3.org/2000/svg}svg")
        self.assertEqual(root.get("viewBox"), "0 0 64 64")
        for banned in ("<script", "href", "url(", "<style", "<foreignObject", "on"+"load"):
            self.assertNotIn(banned, raw)

    def test_ico_holds_16_32_48_png_frames(self):
        data = (ROOT / "web/icons/favicon.ico").read_bytes()
        reserved, kind, count = struct.unpack("<HHH", data[:6])
        self.assertEqual((reserved, kind, count), (0, 1, 3))
        sizes = []
        for i in range(count):
            w, h, _, _, _, _, length, offset = struct.unpack("<BBBBHHII", data[6 + 16 * i:22 + 16 * i])
            frame = data[offset:offset + length]
            self.assertEqual(png_size(frame), (w, h))
            sizes.append(w)
        self.assertEqual(sizes, [16, 32, 48])

    def test_apple_touch_icon_is_180px_png(self):
        self.assertEqual(png_size((ROOT / "web/icons/apple-touch-icon.png").read_bytes()), (180, 180))

    def test_allowlist_is_exact_and_files_exist(self):
        self.assertEqual(set(web_panel_assets.PUBLIC_ICONS),
                         {"/favicon.svg", "/favicon.ico", "/apple-touch-icon.png"})
        for filename, _ in web_panel_assets.PUBLIC_ICONS.values():
            self.assertTrue((ROOT / filename).is_file(), filename)


class FaviconHttp(unittest.TestCase):
    """Real server: icons load without a session; nothing else becomes public."""

    @classmethod
    def setUpClass(cls):
        cls.old_env = {k: os.environ.get(k) for k in (
            "ARENA_AUTH_USERNAME", "ARENA_AUTH_PASSWORD_HASH", "ARENA_AUTH_SESSION_SECRET")}
        os.environ.update({
            "ARENA_AUTH_USERNAME": "arena",
            "ARENA_AUTH_PASSWORD_HASH": server.arena_auth.hash_password("test-only-password-for-arena"),
            "ARENA_AUTH_SESSION_SECRET": server.arena_auth._b64e(b"test-only-session-secret-value-123456789"),
        })
        cls.http = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.thread = threading.Thread(target=cls.http.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.http.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.http.shutdown()
        cls.http.server_close()
        cls.thread.join(timeout=2)
        for key, value in cls.old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def get(self, path):
        try:
            with urllib.request.urlopen(self.base + path) as response:
                return response.status, response.read(), response.headers
        except urllib.error.HTTPError as error:
            return error.code, error.read(), error.headers

    def test_icons_served_without_session(self):
        expected = {"/favicon.svg": "image/svg+xml", "/favicon.ico": "image/x-icon",
                    "/apple-touch-icon.png": "image/png"}
        for path, content_type in expected.items():
            status, body, headers = self.get(path)
            self.assertEqual(status, 200, path)
            self.assertEqual(headers["Content-Type"], content_type)
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
            self.assertEqual(body, (ROOT / web_panel_assets.PUBLIC_ICONS[path][0]).read_bytes())
        _, _, svg_headers = self.get("/favicon.svg")
        self.assertEqual(svg_headers["Content-Security-Policy"], "default-src 'none'")

    def test_other_paths_stay_behind_login(self):
        for path in ("/assets/arena.css", "/favicon.png", "/icons/favicon.svg", "/web/icons/favicon.svg",
                     "/favicon.svg/", "/api/state"):
            status, _, _ = self.get(path)
            self.assertEqual(status, 401, path)


if __name__ == "__main__":
    unittest.main()
