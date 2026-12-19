"""AG-01.5 fixture-only E01–E14 and N01–N20."""
import ast
from dataclasses import replace
from pathlib import Path
import unittest

from tools import arena_graph_offline as ag


def response(body="[]", **kwargs):
    return ag.FixtureResponse(body=body, **kwargs)


def fixture(req, *responses):
    return ag.MockTransport({req: responses})


def collect(req, transport):
    return ag.SnapshotStore().collect(
        transport, req.operation, number=req.number, per_page=req.per_page, state=req.state
    )


def link(req, rel="next"):
    return f'<{req.url}>; rel="{rel}"'


class OfflineContract(unittest.TestCase):
    def assert_denied(self, req):
        transport = ag.MockTransport({})
        with self.assertRaisesRegex(ag.Denied, "^REQUEST_DENIED$"):
            transport.send(req)
        self.assertEqual(transport.calls, ())

    def test_E01_to_E14(self):
        paths = ("", "/issues", "/pulls", "/issues/7", "/pulls/7",
                 "/issues/7/comments", "/issues/7/timeline", "/labels", "/issues/7/labels",
                 "/issues/7/sub_issues", "/issues/7/dependencies/blocked_by",
                 "/issues/7/dependencies/blocking", "/pulls/7/files", "/issues/7/parent")
        for operation, path in zip(ag.Operation, paths, strict=True):
            with self.subTest(operation=operation):
                listed = operation.value not in ("E01", "E04", "E05", "E14")
                number = 7 if "/7" in path else None
                req = ag.request(operation, number=number)
                query = "?page=1&per_page=100" if listed else ""
                if operation.value in ("E02", "E03"):
                    query += "&state=all"
                self.assertEqual(req.url, ag.ORIGIN + ag.ROOT + path + query)
                transport = fixture(req, response("[{}]" if listed else "{}"))
                result = collect(req, transport)
                self.assertEqual((result.mode, result.status, result.count, result.pages),
                                 ("FIXTURE_ONLY", "COMPLETE", 1, 1))
                self.assertEqual(result.closing_references, "UNKNOWN")
                self.assertEqual(result.closing_references_coverage, "PARTIAL")
                self.assertEqual(transport.calls, (req,))

    def test_N01_post(self):
        self.assert_denied(replace(ag.request(ag.Operation.E01), method="POST"))

    def test_N02_mutating_methods(self):
        for method in ("PATCH", "PUT", "DELETE", "HEAD", "get"):
            self.assert_denied(replace(ag.request(ag.Operation.E01), method=method))

    def test_N03_graphql_mutation(self):
        self.assert_denied(replace(ag.request(ag.Operation.E01),
                                   method="POST", url=ag.ORIGIN + "/graphql"))

    def test_N04_arbitrary_graphql(self):
        for op in ("query", "batch", "unknown", "extra_variables", "GQL01", "GQL02"):
            with self.assertRaises(ag.Denied):
                ag.request(op)
        with self.assertRaises(TypeError):
            ag.request(ag.Operation.E01, body={"query": "{viewer{login}}"})

    def test_N05_subscription(self):
        self.assert_denied(replace(ag.request(ag.Operation.E01), url=ag.ORIGIN + "/graphql",
                                   method="POST"))
        with self.assertRaises(ag.Denied):
            ag.request("subscription")

    def test_N06_other_repo(self):
        req = ag.request(ag.Operation.E02)
        for target in ("MarVinPL/other", "other/ai-chess-arena", "marvinpl/ai-chess-arena"):
            self.assert_denied(replace(req, url=req.url.replace("MarVinPL/ai-chess-arena", target)))

    def test_N07_other_origin(self):
        req = ag.request(ag.Operation.E01)
        for target in ("http://api.github.com", "https://api.github.com:443",
                       "https://api.github.com.evil.example", "https://other.invalid"):
            self.assert_denied(replace(req, url=req.url.replace(ag.ORIGIN, target)))

    def test_N08_userinfo_encoding_traversal(self):
        req = ag.request(ag.Operation.E04, number=7)
        for target in (req.url.replace("api.github.com", "x@api.github.com"),
                       req.url.replace("/issues/", "/../issues/"),
                       req.url.replace("/issues/", "/issues%2f"),
                       req.url.replace("/issues/", "/issues%5C"),
                       req.url + "#fragment", req.url + "/", req.url + "\n"):
            self.assert_denied(replace(req, url=target))

    def test_N09_unknown_endpoint(self):
        req = ag.request(ag.Operation.E01)
        for route in ("/actions", "/git/refs", "/contents", "/issues/7/assignees", "/"):
            self.assert_denied(replace(req, url=req.url + route))

    def test_N10_parameters(self):
        for number in (0, -1, True, 1.0, "1", ag.SAFE_INT + 1):
            with self.assertRaises(ag.Denied):
                ag.request(ag.Operation.E04, number=number)
        for args in ({"page": 0}, {"page": True}, {"per_page": 101}, {"per_page": 0},
                     {"state": "ALL"}, {"number": 7}, {"page": ag.SAFE_INT + 1}):
            with self.assertRaises(ag.Denied):
                ag.request(ag.Operation.E02, **args)
        with self.assertRaises(ag.Denied):
            ag.request(ag.Operation.E01, page=1)
        with self.assertRaises(ag.Denied):
            ag.request(ag.Operation.E08, state="open")
        req = ag.request(ag.Operation.E02)
        self.assert_denied(replace(req, url=req.url + "&page=2"))
        self.assert_denied(replace(req, url=req.url + "&sort=created"))
        self.assertEqual(ag.request(ag.Operation.E04, number=ag.SAFE_INT).number, ag.SAFE_INT)

    def test_N11_redirect(self):
        req = ag.request(ag.Operation.E01)
        for status in (301, 302, 307, 308):
            transport = fixture(req, response(status=status))
            self.assertEqual(collect(req, transport).reason, "REDIRECT_DENIED")
            self.assertEqual(transport.calls, (req,))

    def test_N12_link_scope(self):
        req = ag.request(ag.Operation.E06, number=7)
        nxt = ag.request(ag.Operation.E06, number=7, page=2)
        for url in (nxt.url.replace("/7/", "/8/"), nxt.url.replace("api.github.com", "evil.invalid"),
                    nxt.url.replace("/comments", "/timeline"), nxt.url + "&page=3",
                    nxt.url.replace("per_page=100", "per_page=1"),
                    nxt.url.replace("/comments", "/%63omments"), nxt.url + "&cursor=opaque"):
            transport = fixture(req, response("[{}]", link=f'<{url}>; rel="next"'))
            self.assertEqual(collect(req, transport).reason, "LINK_DENIED")
            self.assertEqual(transport.calls, (req,))

    def test_N13_cycles_limits_and_files_cap(self):
        req = ag.request(ag.Operation.E08)
        for target in (req, ag.request(ag.Operation.E08, page=3)):
            self.assertEqual(collect(req, fixture(req, response("[{}]", link=link(target)))).reason,
                             "LINK_DENIED")
        fixture_map = {}
        for page in range(1, ag.MAX_PAGES + 1):
            cur = ag.request(ag.Operation.E08, page=page)
            nxt = ag.request(ag.Operation.E08, page=page + 1)
            fixture_map[cur] = [response("[{}]", link=link(nxt))]
        transport = ag.MockTransport(fixture_map)
        self.assertEqual(collect(req, transport).reason, "PAGE_LIMIT")
        self.assertEqual(len(transport.calls), ag.MAX_PAGES)
        fixture_map = {}
        for page in range(1, 31):
            cur = ag.request(ag.Operation.E13, number=7, page=page)
            nxt = ag.request(ag.Operation.E13, number=7, page=page + 1)
            fixture_map[cur] = [response("[" + ",".join(["{}"] * 100) + "]",
                                         link=link(nxt) if page < 30 else "")]
        result = collect(ag.request(ag.Operation.E13, number=7), ag.MockTransport(fixture_map))
        self.assertEqual((result.status, result.count, result.reason), ("PARTIAL", 3000, "FILES_LIMIT"))

    def test_N14_permanent_errors(self):
        req = ag.request(ag.Operation.E04, number=7)
        for status in (401, 403, 404):
            transport = fixture(req, response(status=status), response("{}"))
            self.assertEqual(collect(req, transport).reason, "HTTP_DENIED")
            self.assertEqual(transport.calls, (req,))

    def test_N15_bounded_retry(self):
        req = ag.request(ag.Operation.E08)
        for status in (429, 500, 503, 599):
            transport = fixture(req, *[response(status=status)] * 4)
            self.assertEqual(collect(req, transport).reason, "RETRY_LIMIT")
            self.assertEqual(transport.calls, (req,) * ag.MAX_ATTEMPTS)
        transport = fixture(req, response(status=429), response(status=503), response("[{}]"))
        self.assertEqual(collect(req, transport).status, "COMPLETE")
        self.assertEqual(transport.calls, (req,) * 3)

    def test_N16_timeout_invalid_json(self):
        req = ag.request(ag.Operation.E08)
        self.assertEqual(collect(req, fixture(req, response(timeout=True))).reason, "TIMEOUT")
        for body in ("not json", "[", "null", "[1]", "{}", '[{"a":1,"a":2}]',
                     '[{"a":NaN}]', " " * (ag.MAX_BYTES + 1)):
            self.assertEqual(collect(req, fixture(req, response(body))).reason, "JSON_INVALID")

    def test_N17_graphql_off(self):
        with self.assertRaises(ag.Denied):
            ag.request("GQL02")
        self.assert_denied(replace(ag.request(ag.Operation.E01), url=ag.ORIGIN + "/graphql"))

    def test_N18_no_credentials_no_fallback(self):
        req = ag.request(ag.Operation.E01)
        self.assertEqual(collect(req, ag.MockTransport({})).reason, "FIXTURE_MISSING")
        with self.assertRaises(TypeError):
            ag.MockTransport({}, token="synthetic")
        with self.assertRaises(ag.Denied):
            collect(req, object())

    def test_N19_redaction(self):
        req = ag.request(ag.Operation.E08)
        sentinel = "SYNTHETIC_SECRET_MARKER"
        for resp in (response(sentinel), response(status=403, body=sentinel),
                     response('[{"title":"' + sentinel + '"}]'),
                     response("[{}]", link=sentinel)):
            result = collect(req, fixture(req, resp))
            self.assertNotIn(sentinel, repr(result))
            self.assertNotIn(sentinel, repr(resp))
        parsed = ast.parse(Path(ag.__file__).read_text())
        imports = {alias.name for node in ast.walk(parsed)
                   if isinstance(node, ast.Import) for alias in node.names}
        imports.update(node.module for node in ast.walk(parsed) if isinstance(node, ast.ImportFrom))
        self.assertEqual(imports, {"dataclasses", "enum", "json", "re", "types"})
        self.assertFalse(any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                             and n.func.id in {"print", "open", "exec", "eval"} for n in ast.walk(parsed)))

    def test_N20_snapshot_guard_no_dashboard_authority(self):
        store = ag.SnapshotStore()
        req = ag.request(ag.Operation.E02)
        complete = store.collect(fixture(req, response("[{}]")), req.operation)
        partial = store.collect(fixture(req, response(status=403)), req.operation)
        self.assertEqual((complete.status, partial.status), ("COMPLETE", "PARTIAL"))
        self.assertIs(store.complete(req), complete)
        self.assertIs(store.partial(req), partial)
        with self.assertRaises(ag.Denied):
            store.collect(object(), req.operation)
        self.assert_denied(replace(req, method="DELETE"))

    def test_positive_pagination(self):
        req = ag.request(ag.Operation.E02, per_page=1, state="open")
        nxt = ag.request(ag.Operation.E02, page=2, per_page=1, state="open")
        reordered = nxt.url.split("?")[0] + "?state=open&per_page=1&page=2"
        transport = ag.MockTransport({req: [response("[{}]", link=f'<{reordered}>; rel="next"')],
                                      nxt: [response("[{}]", link=link(req, "prev"))]})
        result = collect(req, transport)
        self.assertEqual((result.status, result.count, result.pages), ("COMPLETE", 2, 2))
        self.assertEqual(transport.calls, (req, nxt))

    def test_pagination_invalid_relation_metadata(self):
        req = ag.request(ag.Operation.E08, per_page=1)
        nxt = ag.request(ag.Operation.E08, per_page=1, page=2)
        for header in (link(nxt) + ", " + link(nxt),
                       link(nxt) + ", " + link(req, "last"),
                       link(nxt) + ", " + link(nxt, "first"),
                       link(req, "prev"), link(nxt) + "\n"):
            transport = fixture(req, response("[{}]", link=header))
            self.assertEqual(collect(req, transport).reason, "LINK_DENIED")
            self.assertEqual(transport.calls, (req,))

    def test_pagination_empty_and_oversize(self):
        req = ag.request(ag.Operation.E08, per_page=1)
        nxt = ag.request(ag.Operation.E08, per_page=1, page=2)
        self.assertEqual(collect(req, fixture(req, response("[]", link=link(nxt)))).reason,
                         "EMPTY_PAGE_WITH_NEXT")
        self.assertEqual(collect(req, fixture(req, response("[{},{}]"))).reason, "PAGE_SIZE_INVALID")
        self.assertEqual(collect(req, fixture(req, response("[{}]", link=link(nxt, "last")))).reason,
                         "LINK_DENIED")


    @staticmethod
    def _ag6_pages():
        return tuple(ag.request(ag.Operation.E08, per_page=1, page=n)
                     for n in range(1, 5))

    @staticmethod
    def _ag6_transport(pages, headers):
        return ag.MockTransport({
            req: [response('[{"id":%d}]' % req.page, link=header)]
            for req, header in zip(pages, headers)
        })

    def _ag6_seed(self, pages):
        p1, p2, p3, _ = pages
        store = ag.SnapshotStore()
        transport = self._ag6_transport(pages, (
            link(p2) + ", " + link(p3, "last"), link(p3), ""))
        old = store.collect(transport, p1.operation, per_page=1)
        self.assertEqual((old.status, old.count, old.pages), ("COMPLETE", 3, 3))
        return store, old

    def _ag6_assert_partial(self, pages, headers, expected_pages):
        store, old = self._ag6_seed(pages)
        transport = self._ag6_transport(pages, headers)
        result = store.collect(transport, pages[0].operation, per_page=1)
        self.assertEqual((result.status, result.reason, result.pages, result.count),
                         ("PARTIAL", "LINK_DENIED", expected_pages, expected_pages))
        self.assertIs(store.complete(pages[0]), old)
        self.assertIs(store.partial(pages[0]), result)
        self.assertEqual(transport.calls, pages[:expected_pages])

    def test_AG6_R1a_early_end_after_last(self):
        pages = self._ag6_pages()
        p1, p2, p3, _ = pages
        for premature in ("", link(p1, "prev")):
            with self.subTest(premature=premature):
                self._ag6_assert_partial(pages, (
                    link(p2) + ", " + link(p3, "last"), premature), 2)

    def test_AG6_R1b_last_drift(self):
        pages = self._ag6_pages()
        _, p2, p3, p4 = pages
        for drift in (link(p2, "last"), link(p3) + ", " + link(p4, "last")):
            with self.subTest(drift=drift):
                self._ag6_assert_partial(pages, (
                    link(p2) + ", " + link(p3, "last"), drift, ""), 2)

    def test_AG6_R1_next_past_known_last(self):
        pages = self._ag6_pages()
        _, p2, p3, _ = pages
        self._ag6_assert_partial(pages, (
            link(p2) + ", " + link(p2, "last"), link(p3), ""), 2)

    def test_AG6_R1_last_first_seen_mid_collection(self):
        pages = self._ag6_pages()
        _, p2, p3, p4 = pages
        self._ag6_assert_partial(pages, (
            link(p2), link(p3) + ", " + link(p4, "last"), ""), 3)

    def test_AG6_R1_valid_last_controls(self):
        pages = self._ag6_pages()
        _, p2, p3, _ = pages
        for headers in (
            (link(p2), ""),
            (link(p2) + ", " + link(p3, "last"), link(p3), ""),
            (link(p2) + ", " + link(p3, "last"),
             link(p3) + ", " + link(p3, "last"), link(p3, "last")),
            (link(p2), link(p3) + ", " + link(p3, "last"), ""),
        ):
            with self.subTest(headers=headers):
                store, old = self._ag6_seed(pages)
                transport = self._ag6_transport(pages, headers)
                result = store.collect(transport, pages[0].operation, per_page=1)
                self.assertEqual((result.status, result.reason, result.pages, result.count),
                                 ("COMPLETE", "END_OF_FIXTURE", len(headers), len(headers)))
                self.assertIs(store.complete(pages[0]), result)
                self.assertIsNot(result, old)
                self.assertIsNone(store.partial(pages[0]))
                self.assertEqual(transport.calls, pages[:len(headers)])


if __name__ == "__main__":
    unittest.main()
