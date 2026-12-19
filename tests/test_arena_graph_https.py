"""AG-01.9: offline tests for the read-only HTTPS transport (no network, no real token)."""
import ast
from dataclasses import replace
from pathlib import Path
import json
import ssl
import tempfile
import unittest

from tools import arena_graph_https as hx
from tools import arena_graph_offline as ag

TOKEN = "SYNTHETICTOKEN_" + "x" * 24
REPO_ID = 4242


class FakeResponse:
    def __init__(self, status=200, body=b"[]", headers=None):
        self.status = status
        self._body = body
        self._headers = headers or {}
        self.read_sizes = []

    def getheader(self, name):
        return self._headers.get(name)

    def read(self, size):
        self.read_sizes.append(size)
        return self._body[:size]


class FakeNet:
    """Records every connection and request; replies from a queue keyed by path."""

    def __init__(self, replies=None, error=None):
        self.replies = {k: list(v) for k, v in (replies or {}).items()}
        self.error = error
        self.connections = []
        self.requests = []
        self.bodies = []

    def factory(self, host, port, timeout, context):
        net = self

        class Conn:
            def request(self, method, path, headers, body=None):
                net.requests.append((method, path, dict(headers)))
                net.bodies.append(body)
                if net.error:
                    raise net.error

            def getresponse(self):
                path = net.requests[-1][1]
                return net.replies[path].pop(0)

            def close(self):
                pass

        self.connections.append((host, port, timeout, context))
        return Conn()


def json_bytes(doc):
    return json.dumps(doc).encode()


def path(req):
    return req.url[len(ag.ORIGIN):]


def transport(net, **kw):
    return hx.HttpsTransport(TOKEN, connection_factory=net.factory, clock=lambda: 0.0,
                             sleep=lambda _: None, min_interval=0, **kw)


def link(req, rel="next"):
    return f'<{req.url}>; rel="{rel}"'


class HttpsContract(unittest.TestCase):
    def test_H01_request_shape_and_tls(self):
        req = ag.request(ag.Operation.E01)
        net = FakeNet({path(req): [FakeResponse(body=b'{"id":1,"full_name":"MarVinPL/ai-chess-arena"}',
                                                headers={"X-RateLimit-Remaining": "4999"})]})
        resp = transport(net).send(req)
        self.assertEqual((resp.status, resp.rate_remaining), (200, 4999))
        host, port, timeout, context = net.connections[0]
        self.assertEqual((host, port, timeout), ("api.github.com", 443, 10))
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        method, sent_path, headers = net.requests[0]
        self.assertEqual((method, sent_path), ("GET", "/repos/MarVinPL/ai-chess-arena"))
        self.assertEqual(set(headers), {"Accept", "Authorization", "User-Agent", "X-GitHub-Api-Version"})
        self.assertEqual(headers["Authorization"], "Bearer " + TOKEN)

    def test_H02_denied_before_network(self):
        base = ag.request(ag.Operation.E08)
        for req in (replace(base, method="POST"), replace(base, method="DELETE"),
                    replace(base, url=ag.ORIGIN + "/graphql"),
                    replace(base, url=base.url.replace("ai-chess-arena", "other")),
                    replace(base, url=base.url.replace("api.github.com", "evil.invalid")),
                    object()):
            net = FakeNet()
            with self.assertRaises(ag.Denied):
                transport(net).send(req)
            self.assertEqual((net.connections, net.requests), ([], []))

    def test_H03_redirect_not_followed(self):
        req = ag.request(ag.Operation.E01)
        for status in (301, 302, 307, 308):
            net = FakeNet({path(req): [FakeResponse(status, b"", {"Location": "https://evil.invalid/"})]})
            pages, reason = hx.collect_pages(transport(net), ag.Operation.E01, repo_id=REPO_ID)
            self.assertEqual(reason, "REDIRECT_DENIED")
            self.assertEqual(len(net.requests), 1)

    def test_H04_bounded_read_and_oversize(self):
        req = ag.request(ag.Operation.E08)
        big = FakeResponse(body=b"[" + b" " * ag.MAX_BYTES + b"]")
        net = FakeNet({path(req): [big]})
        pages, reason = hx.collect_pages(transport(net), ag.Operation.E08, repo_id=REPO_ID)
        self.assertEqual(reason, "JSON_INVALID")
        self.assertEqual(big.read_sizes, [ag.MAX_BYTES + 1])

    def test_H05_network_errors_are_redacted_timeouts(self):
        req = ag.request(ag.Operation.E01)
        for error in (TimeoutError(TOKEN), OSError(TOKEN), ssl.SSLError(TOKEN)):
            net = FakeNet(error=error)
            pages, reason = hx.collect_pages(transport(net), ag.Operation.E01, repo_id=REPO_ID)
            self.assertEqual(reason, "TIMEOUT")
            self.assertNotIn(TOKEN, repr(pages))

    def test_H06_token_never_exposed(self):
        net = FakeNet()
        t = transport(net)
        self.assertNotIn(TOKEN, repr(t))
        self.assertNotIn(TOKEN, str(vars(t).get("_token", "")))
        for bad in ("short", TOKEN + "\n", TOKEN + " ", TOKEN + "/", "x" * 1100, None):
            with self.assertRaises(hx.CredentialError) as ctx:
                hx.HttpsTransport(bad)
            self.assertNotIn(str(bad), str(ctx.exception).replace("CREDENTIAL_INVALID", ""))

    def test_H07_load_token_from_credentials_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "github-token"
            target.write_text(TOKEN + "\n")
            self.assertEqual(hx.load_token({"CREDENTIALS_DIRECTORY": directory}), TOKEN)
            for content in (b"bad token\n", b"\xff" * 30, b"x" * 1100):
                target.write_bytes(content)
                with self.assertRaisesRegex(hx.CredentialError, "^CREDENTIAL_INVALID$"):
                    hx.load_token({"CREDENTIALS_DIRECTORY": directory})
        for env in ({}, {"CREDENTIALS_DIRECTORY": "relative"}, {"CREDENTIALS_DIRECTORY": "/nonexistent-ag19"},
                    {"GITHUB_TOKEN": TOKEN}):
            with self.assertRaisesRegex(hx.CredentialError, "^CREDENTIAL_MISSING$"):
                hx.load_token(env)

    def test_H08_pagination_retry_projection(self):
        p1 = ag.request(ag.Operation.E08)
        p2 = ag.request(ag.Operation.E08, page=2)
        row = b'{"id":%d,"name":"hold","color":"ff0000","description":"SECRET_TEXT","url":"x"}'
        net = FakeNet({
            path(p1): [FakeResponse(429), FakeResponse(body=b"[" + row % 1 + b"]",
                                                       headers={"Link": link(p2) + ", " + link(p2, "last")})],
            path(p2): [FakeResponse(body=b"[" + row % 2 + b"]", headers={"Link": link(p1, "prev")})],
        })
        pages, reason = hx.collect_pages(transport(net), ag.Operation.E08, repo_id=REPO_ID)
        self.assertEqual(reason, "END")
        self.assertEqual([(p.page, p.attempts, p.next_page, p.declared_last) for p in pages],
                         [(1, ((429, "HTTP"), (200, "HTTP")), 2, 2), (2, ((200, "HTTP"),), None, None)])
        self.assertEqual(pages[0].records, ({"id": 1, "name": "hold", "color": "ff0000"},))
        self.assertNotIn("SECRET_TEXT", repr(pages) + repr([p.records for p in pages]))

    def test_H09_issues_cursor_pagination(self):
        p1 = ag.request(ag.Operation.E02)
        cursor = "Y3Vyc29yOnYyOpLPAAABolDf4HjPAAAAAZgucE4%3D"
        p2 = ag.request(ag.Operation.E02, page=2, after=cursor)
        nxt = p1.url.split("?")[0] + f"?state=all&per_page=100&page=2&after={cursor}"
        prev = p1.url.split("?")[0] + f"?state=all&per_page=100&page=1&before={cursor}"
        issue = b'{"id":11,"number":1,"state":"open","updated_at":"2026-12-19T00:00:00Z","title":"T"}'
        pr = b'{"id":12,"number":2,"state":"closed","updated_at":"2026-12-19T00:00:00Z","pull_request":{}}'
        net = FakeNet({path(p1): [FakeResponse(body=b"[" + issue + b"]", headers={"Link": f'<{nxt}>; rel="next"'})],
                       path(p2): [FakeResponse(body=b"[" + pr + b"]", headers={"Link": f'<{prev}>; rel="prev"'})]})
        pages, reason = hx.collect_pages(transport(net), ag.Operation.E02, repo_id=REPO_ID)
        self.assertEqual(reason, "END")
        self.assertEqual([p.records[0]["is_pr"] for p in pages], [False, True])
        for bad in (f"?state=all&per_page=100&page=2&before={cursor}",          # before on next
                    "?state=all&per_page=100&page=2&after=bad$cursor",
                    f"?state=all&per_page=100&page=2&after={cursor}&after={cursor}"):
            net = FakeNet({path(p1): [FakeResponse(body=b"[" + issue + b"]",
                                                   headers={"Link": f'<{p1.url.split("?")[0]}{bad}>; rel="next"'})]})
            self.assertEqual(hx.collect_pages(transport(net), ag.Operation.E02, repo_id=REPO_ID)[1], "LINK_DENIED")
        e08 = ag.request(ag.Operation.E08)
        with self.assertRaises(ag.Denied):
            ag.request(ag.Operation.E08, page=2, after=cursor)
        net = FakeNet({path(e08): [FakeResponse(body=b"[]", headers={"Link": f'<{e08.url.replace("page=1", "page=2")}&after={cursor}>; rel="next"'})]})
        self.assertEqual(hx.collect_pages(transport(net), ag.Operation.E08, repo_id=REPO_ID)[1], "LINK_DENIED")

    def test_H09b_numeric_repository_links(self):
        p1 = ag.request(ag.Operation.E03)
        p2 = ag.request(ag.Operation.E03, page=2)
        numeric = lambda req: req.url.replace("/repos/MarVinPL/ai-chess-arena", "/repositories/1455990629")
        net = FakeNet({path(p1): [FakeResponse(body=b'[{"id":1,"number":1,"state":"open","updated_at":"2026-12-19T00:00:00Z","draft":false}]',
                                               headers={"Link": f'<{numeric(p2)}>; rel="next", <{numeric(p2)}>; rel="last"'})],
                       path(p2): [FakeResponse(body=b'[{"id":2,"number":2,"state":"open","updated_at":"2026-12-19T00:00:00Z","draft":false}]')]})
        tr = transport(net)
        pages, reason = hx.collect_pages(tr, ag.Operation.E03, repo_id=REPO_ID)
        self.assertEqual(reason, "END")
        self.assertEqual(tr.calls[1], p2)                       # reconstructed canonical /repos form
        for other in ("/repositories/1", "/repositories/14559906290", "/repositories/1455990629/../x"):
            bad = p2.url.replace("/repos/MarVinPL/ai-chess-arena", other)
            net = FakeNet({path(p1): [FakeResponse(body=b"[{}]", headers={"Link": f'<{bad}>; rel="next"'})]})
            self.assertEqual(hx.collect_pages(transport(net), ag.Operation.E03, repo_id=REPO_ID)[1], "LINK_DENIED")

    def test_H10_rate_floor_and_pacing(self):
        p1 = ag.request(ag.Operation.E08)
        p2 = ag.request(ag.Operation.E08, page=2)
        net = FakeNet({path(p1): [FakeResponse(body=b'[{"id":1,"name":"a","color":"000000"}]',
                                               headers={"Link": link(p2), "X-RateLimit-Remaining": "150"})]})
        pages, reason = hx.collect_pages(transport(net), ag.Operation.E08, repo_id=REPO_ID)
        self.assertEqual((reason, len(net.requests)), ("RATE_FLOOR", 1))
        sleeps, now = [], [0.0]
        t = hx.HttpsTransport(TOKEN, connection_factory=FakeNet({path(p1): [FakeResponse(), FakeResponse()]}).factory,
                              clock=lambda: now[0], sleep=sleeps.append, min_interval=0.9)
        t.send(p1)
        now[0] = 0.3
        t.send(p1)
        self.assertEqual([round(s, 3) for s in sleeps], [0.6])

    def test_H11_permanent_errors_no_retry_and_retry_limit(self):
        req = ag.request(ag.Operation.E04, number=7)
        for status in (401, 403, 404):
            net = FakeNet({path(req): [FakeResponse(status)]})
            self.assertEqual(hx.collect_pages(transport(net), ag.Operation.E04, repo_id=REPO_ID, number=7)[1],
                             "HTTP_DENIED")
            self.assertEqual(len(net.requests), 1)
        net = FakeNet({path(req): [FakeResponse(503)] * 3})
        self.assertEqual(hx.collect_pages(transport(net), ag.Operation.E04, repo_id=REPO_ID, number=7)[1],
                         "RETRY_LIMIT")
        self.assertEqual(len(net.requests), ag.MAX_ATTEMPTS)

    def test_H12_only_https_transport_accepted(self):
        with self.assertRaises(ag.Denied):
            hx.collect_pages(ag.MockTransport({}), ag.Operation.E01, repo_id=REPO_ID)
        with self.assertRaises(ag.Denied):
            hx.collect_pages(object(), ag.Operation.E01, repo_id=REPO_ID)

    def test_H14_qualify_summary_has_no_records(self):
        replies = {}
        for op, number in hx.QUALIFICATION_PLAN:
            operation = ag.Operation(op)
            listed = ag.RULES[operation].listed
            req = ag.request(operation, number=number, per_page=100 if listed else None,
                             state="all" if ag.RULES[operation].state else None)
            body = b'[{"id":1,"name":"SECRET_TEXT","color":"000000","title":"SECRET_TEXT"}]' if listed \
                else b'{"id":1,"number":%d,"full_name":"MarVinPL/ai-chess-arena","title":"SECRET_TEXT"}' % (number or 0)
            replies[path(req)] = [FakeResponse(404 if op == "E14" else 200, body)]
        result = hx.qualify(transport(FakeNet(replies)))
        self.assertEqual(result["requests"], len(hx.QUALIFICATION_PLAN))
        self.assertEqual([s["reason"] for s in result["scopes"]].count("HTTP_DENIED"), 1)
        self.assertNotIn("SECRET_TEXT", repr(result))

    def _app(self, replies, clock):
        net = FakeNet(replies)
        source = hx.AppTokenSource(11, 22, b"-----BEGIN SYNTHETIC KEY-----\nKEYMATERIAL\n",
                                   connection_factory=net.factory, clock=lambda: clock[0],
                                   signer=lambda app, key, now: "JWT.%d.%d" % (app, int(now)))
        return net, source

    @staticmethod
    def _minted(token, expires="2026-12-19T05:00:00Z", permissions=None, repos=("ai-chess-arena",)):
        doc = {"token": token, "expires_at": expires,
               "permissions": permissions or dict(hx.APP_PERMISSIONS),
               "repositories": [{"name": r, "full_name": "MarVinPL/" + r} for r in repos]}
        return FakeResponse(201, json_bytes(doc))

    def test_H15_app_token_mint_and_refresh(self):
        mint_path = "/app/installations/22/access_tokens"
        t1 = "ghs_" + "a" * 36
        t2 = "ghs_" + "b" * 200 + "." + "c" * 100 + "-d." + "e" * 80   # long dotted installation token
        start = 1797652800.0  # 2026-12-19T04:00:00Z
        clock = [start]
        net, source = self._app({mint_path: [self._minted(t1), self._minted(t2, "2026-12-19T06:00:00Z")]}, clock)
        self.assertEqual(source.token(), t1)
        method, sent_path, headers = net.requests[0]
        self.assertEqual((method, sent_path, headers["Authorization"]), ("POST", mint_path, "Bearer JWT.11.%d" % start))
        self.assertEqual(source.token(), t1)          # cached
        clock[0] = start + 3600 - 299                 # inside refresh margin
        self.assertEqual(source.token(), t2)
        self.assertEqual(source.mints, 2)
        self.assertNotIn("KEYMATERIAL", repr(source))
        self.assertNotIn(t2, repr(source))
        req = ag.request(ag.Operation.E01)
        net.replies[path(req)] = [FakeResponse(body=b'{"id":1,"full_name":"MarVinPL/ai-chess-arena"}')]
        tr = hx.HttpsTransport(source, connection_factory=net.factory, clock=lambda: 0.0,
                               sleep=lambda _: None, min_interval=0)
        tr.send(req)
        self.assertEqual(net.requests[-1][2]["Authorization"], "Bearer " + t2)

    def test_H16_app_token_fail_closed(self):
        mint_path = "/app/installations/22/access_tokens"
        good = "ghs_" + "c" * 36
        for reply, code in ((FakeResponse(401, b"{}"), "CREDENTIAL_UNAVAILABLE"),
                            (FakeResponse(201, b"not json"), "CREDENTIAL_UNAVAILABLE"),
                            (self._minted(good, permissions={**hx.APP_PERMISSIONS, "contents": "read"}), "CREDENTIAL_SCOPE"),
                            (self._minted(good, permissions={"metadata": "read", "issues": "write", "pull_requests": "read"}), "CREDENTIAL_SCOPE"),
                            (self._minted(good, repos=("ai-chess-arena", "other")), "CREDENTIAL_SCOPE"),
                            (self._minted("bad token"), "CREDENTIAL_SCOPE")):
            net, source = self._app({mint_path: [reply]}, [1797652800.0])
            with self.assertRaisesRegex(hx.CredentialError, "^" + code + "$"):
                source.token()
        def boom(*_):
            raise RuntimeError("KEYMATERIAL leaked?")
        src = hx.AppTokenSource(1, 2, b"-----BEGIN X-----", connection_factory=FakeNet().factory, signer=boom)
        with self.assertRaisesRegex(hx.CredentialError, "^CREDENTIAL_INVALID$"):
            src.token()
        for args in ((0, 2, b"-----BEGIN"), (1, 2, b"not a key"), ("1", 2, b"-----BEGIN"), (1, 2, b"-----BEGIN" + b"x" * 9000)):
            with self.assertRaises(hx.CredentialError):
                hx.AppTokenSource(*args)
        net, source = self._app({mint_path: [self._minted(good)]}, [1797652800.0])
        source.token()
        self.assertEqual(net.requests[0][0], "POST")
        self.assertEqual(json.loads(net.bodies[0]), {"repositories": ["ai-chess-arena"],
                                                     "permissions": hx.APP_PERMISSIONS})

    def test_H17_load_app_source(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "github-app-key").write_bytes(b"-----BEGIN SYNTHETIC-----\n")
            env = {"CREDENTIALS_DIRECTORY": directory, "ARENA_GRAPH_APP_ID": "11", "ARENA_GRAPH_INSTALLATION_ID": "22"}
            self.assertIn("app_id=11", repr(hx.load_app_source(env)))
            for bad in ({**env, "ARENA_GRAPH_APP_ID": "x"}, {**env, "ARENA_GRAPH_INSTALLATION_ID": ""},
                        {k: v for k, v in env.items() if k != "CREDENTIALS_DIRECTORY"}):
                with self.assertRaisesRegex(hx.CredentialError, "^CREDENTIAL_MISSING$"):
                    hx.load_app_source(bad)

    def test_H13_static_surface(self):
        parsed = ast.parse(Path(hx.__file__).read_text())
        imports = {a.name for n in ast.walk(parsed) if isinstance(n, ast.Import) for a in n.names}
        imports |= {n.module for n in ast.walk(parsed) if isinstance(n, ast.ImportFrom)}
        self.assertEqual(imports, {"dataclasses", "datetime", "http.client", "json", "jwt", "os", "re",
                                   "ssl", "time", "tools.arena_graph_offline"})
        calls = {n.func.id for n in ast.walk(parsed) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
        self.assertFalse(calls & {"print", "exec", "eval", "__import__"})
        source = Path(hx.__file__).read_text()
        for forbidden in ("graphql", "subprocess", "urllib", "import requests", "HTTPS_PROXY", "environ.get(\"GITHUB"):
            self.assertNotIn(forbidden, source)


if __name__ == "__main__":
    unittest.main()
