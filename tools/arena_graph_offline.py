"""AG-01.5: offline-only REST request contract and synthetic snapshot collector."""
from dataclasses import dataclass, field
from enum import Enum
import json
import re
from types import MappingProxyType

ORIGIN = "https://api.github.com"
ROOT = "/repos/MarVinPL/ai-chess-arena"
# AG-01.9c: with GitHub App installation tokens the API emits Link URLs in the
# numeric form /repositories/{id}/...; only this pinned repository ID is accepted.
REPO_ID = 1455990629
ROOT_BY_ID = f"/repositories/{REPO_ID}"
SAFE_INT = 2**53 - 1
MAX_PAGES = 100
MAX_ATTEMPTS = 3
MAX_BYTES = 2_000_000
FILES_LIMIT = 3000
# AG-01.9: live E02 (/issues) paginates with an opaque cursor (after=, prev uses before=).
CURSOR = r"[A-Za-z0-9%_-]{1,512}"
CURSOR_OPS = frozenset(("E02",))


class Operation(str, Enum):
    E01 = "E01"
    E02 = "E02"
    E03 = "E03"
    E04 = "E04"
    E05 = "E05"
    E06 = "E06"
    E07 = "E07"
    E08 = "E08"
    E09 = "E09"
    E10 = "E10"
    E11 = "E11"
    E12 = "E12"
    E13 = "E13"
    E14 = "E14"


@dataclass(frozen=True)
class Rule:
    path: str
    listed: bool = False
    state: bool = False


RULES = MappingProxyType(dict(zip(Operation, (
    Rule(""), Rule("/issues", True, True), Rule("/pulls", True, True),
    Rule("/issues/{n}"), Rule("/pulls/{n}"),
    Rule("/issues/{n}/comments", True), Rule("/issues/{n}/timeline", True),
    Rule("/labels", True), Rule("/issues/{n}/labels", True),
    Rule("/issues/{n}/sub_issues", True),
    Rule("/issues/{n}/dependencies/blocked_by", True),
    Rule("/issues/{n}/dependencies/blocking", True),
    Rule("/pulls/{n}/files", True), Rule("/issues/{n}/parent"),
), strict=True)))


class Denied(ValueError):
    """Fixed diagnostic only; never includes input or underlying exceptions."""


def deny():
    raise Denied("REQUEST_DENIED") from None


def integer(value, maximum=SAFE_INT):
    return type(value) is int and 1 <= value <= maximum


@dataclass(frozen=True)
class Request:
    operation: Operation
    number: int | None
    page: int | None
    per_page: int | None
    state: str | None
    url: str = field(repr=False)
    method: str = "GET"
    after: str | None = field(default=None, repr=False)


def request(operation, *, number=None, page=None, per_page=None, state=None, after=None):
    if type(operation) is not Operation:
        deny()
    rule = RULES[operation]
    if ("{n}" in rule.path and not integer(number)) or (
        "{n}" not in rule.path and number is not None
    ):
        deny()
    path = ROOT + rule.path.format(n=number)
    if rule.listed:
        page = 1 if page is None else page
        per_page = 100 if per_page is None else per_page
        if not integer(page) or not integer(per_page, 100):
            deny()
        if rule.state:
            state = "all" if state is None else state
            if type(state) is not str or state not in ("all", "open", "closed"):
                deny()
        elif state is not None:
            deny()
        path += f"?page={page}&per_page={per_page}"
        if state is not None:
            path += f"&state={state}"
        if after is not None:
            if (operation.value not in CURSOR_OPS or page < 2 or type(after) is not str
                    or re.fullmatch(CURSOR, after) is None):
                deny()
            path += f"&after={after}"
    elif any(x is not None for x in (page, per_page, state, after)):
        deny()
    return Request(operation, number, page, per_page, state, ORIGIN + path, after=after)


def verify(req):
    if type(req) is not Request or type(req.method) is not str or req.method != "GET":
        deny()
    if type(req.url) is not str or req != request(
        req.operation, number=req.number, page=req.page,
        per_page=req.per_page, state=req.state, after=req.after
    ):
        deny()


def link_page(current, url, rel="next"):
    """Parse only literal same-scope URLs, then reconstruct the request."""
    prefix = current.url.split("?", 1)[0] + "?"
    numeric = prefix.replace(ORIGIN + ROOT, ORIGIN + ROOT_BY_ID, 1)
    if len(url) > 1024:
        deny()
    if url.startswith(numeric):
        prefix = numeric
    elif not url.startswith(prefix):
        deny()
    params = {}
    for pair in url[len(prefix):].split("&"):
        match = (re.fullmatch(r"(page|per_page|state)=([a-z0-9]+)", pair)
                 or re.fullmatch(r"(after|before)=(" + CURSOR + ")", pair))
        if not match or match[1] in params:
            deny()
        params[match[1]] = match[2]
    cursor = {"after", "before"} & set(params)
    if cursor and (current.operation.value not in CURSOR_OPS or len(cursor) > 1
                   or ("before" in cursor and rel != "prev")
                   or ("after" in cursor and rel != "next")):
        deny()
    expected = ({"page", "per_page"} | ({"state"} if current.state is not None else set())
                | cursor)
    if set(params) != expected or params["per_page"] != str(current.per_page):
        deny()
    if params.get("state") != current.state:
        deny()
    if not re.fullmatch(r"[1-9][0-9]{0,15}", params["page"]):
        deny()
    page = int(params["page"])
    if "after" in params and page < 2:
        deny()
    # A prev cursor (before=) is validated but never followed; only next carries after=.
    return request(current.operation, number=current.number, page=page,
                   per_page=current.per_page, state=current.state, after=params.get("after"))


def _pagination_step(current, link, known_last):
    """Validate one Link and carry consistent last-page evidence across the collection."""
    verify(current)
    if (type(link) is not str or len(link) > 8192
            or any(ord(c) < 32 or ord(c) > 126 for c in link)):
        deny()
    if link and current.page is None:
        deny()
    relations = {}
    for item in link.split(",") if link else ():
        match = re.fullmatch(r'\s*<([^<>\s]+)>;\s*rel="(next|prev|first|last)"\s*', item)
        if not match or match[2] in relations:
            deny()
        relations[match[2]] = link_page(current, match[1], match[2])
    following = relations.get("next")
    if following is not None and following.page != current.page + 1:
        deny()
    if "first" in relations and relations["first"].page != 1:
        deny()
    if "prev" in relations and relations["prev"].page != current.page - 1:
        deny()
    if "last" in relations:
        declared_last = relations["last"].page
        if known_last is not None and declared_last != known_last:
            deny()
        known_last = declared_last
    if known_last is not None:
        if current.page is None or known_last < current.page or (
            following is None and known_last != current.page
        ) or (following is not None and known_last < following.page):
            deny()
    return following, known_last


def next_request(current, link):
    return _pagination_step(current, link, None)[0]


@dataclass(frozen=True, repr=False)
class FixtureResponse:
    status: int = 200
    body: str = "[]"
    link: str = ""
    timeout: bool = False


class MockTransport:
    """Concrete finite fixture table; no callable, auth, sockets or fallback."""
    def __init__(self, fixtures):
        if type(fixtures) is not dict:
            deny()
        self._fixtures = {}
        self._calls = []
        for req, responses in fixtures.items():
            verify(req)
            if type(responses) not in (tuple, list) or not responses or any(
                type(resp) is not FixtureResponse for resp in responses
            ):
                deny()
            self._fixtures[req] = list(responses)

    @property
    def calls(self):
        return tuple(self._calls)

    def send(self, req):
        verify(req)
        self._calls.append(req)
        queue = self._fixtures.get(req)
        if not queue:
            raise Denied("FIXTURE_MISSING") from None
        return queue.pop(0)


def unique_pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("JSON_INVALID")
        result[key] = value
    return result


def invalid_constant(_):
    raise ValueError("JSON_INVALID")


def decode(resp, listed):
    if type(resp.body) is not str or len(resp.body) > MAX_BYTES:
        raise ValueError("JSON_INVALID")
    if len(resp.body.encode("utf-8")) > MAX_BYTES:
        raise ValueError("JSON_INVALID")
    value = json.loads(resp.body, object_pairs_hook=unique_pairs, parse_constant=invalid_constant)
    if listed:
        if type(value) is not list or any(type(row) is not dict for row in value):
            raise ValueError("JSON_INVALID")
        return len(value)
    if type(value) is not dict:
        raise ValueError("JSON_INVALID")
    return 1


@dataclass(frozen=True)
class Snapshot:
    operation: Operation
    number: int | None
    per_page: int | None
    state: str | None
    status: str
    count: int
    pages: int
    reason: str
    closing_references: str = "UNKNOWN"
    closing_references_coverage: str = "PARTIAL"
    mode: str = "FIXTURE_ONLY"


class SnapshotStore:
    """In-memory only; safe metadata, no free text or raw payloads are exported."""
    def __init__(self):
        self._last_complete = {}
        self._last_partial = {}

    def complete(self, req):
        verify(req)
        return self._last_complete.get(self._key(req))

    def partial(self, req):
        verify(req)
        return self._last_partial.get(self._key(req))

    @staticmethod
    def _key(req):
        return req.operation, req.number, req.per_page, req.state

    def collect(self, transport, operation, *, number=None, per_page=None, state=None):
        if type(transport) is not MockTransport:
            deny()
        req = request(operation, number=number, per_page=per_page, state=state)
        first = req
        count = pages = 0
        known_last = None

        def finish(reason):
            status = "COMPLETE" if reason == "END_OF_FIXTURE" else "PARTIAL"
            snapshot = Snapshot(first.operation, first.number, first.per_page, first.state,
                                status, count, pages, reason)
            target = self._last_complete if status == "COMPLETE" else self._last_partial
            target[self._key(first)] = snapshot
            return snapshot

        while pages < MAX_PAGES:
            for attempt in range(MAX_ATTEMPTS):
                try:
                    resp = transport.send(req)
                except Denied:
                    return finish("FIXTURE_MISSING")
                if type(resp.timeout) is not bool or resp.timeout:
                    return finish("TIMEOUT")
                if type(resp.status) is not int:
                    return finish("STATUS_INVALID")
                if resp.status == 429 or 500 <= resp.status <= 599:
                    if attempt + 1 == MAX_ATTEMPTS:
                        return finish("RETRY_LIMIT")
                    continue
                break
            if resp.status != 200:
                return finish("REDIRECT_DENIED" if 300 <= resp.status < 400 else "HTTP_DENIED")
            try:
                size = decode(resp, RULES[operation].listed)
            except (ValueError, UnicodeError, RecursionError, OverflowError):
                return finish("JSON_INVALID")
            if req.per_page is not None and size > req.per_page:
                return finish("PAGE_SIZE_INVALID")
            pages += 1
            count += size
            if operation is Operation.E13 and count >= FILES_LIMIT:
                return finish("FILES_LIMIT")
            try:
                following, known_last = _pagination_step(req, resp.link, known_last)
            except Denied:
                return finish("LINK_DENIED")
            if following is None:
                return finish("END_OF_FIXTURE")
            if not size:
                return finish("EMPTY_PAGE_WITH_NEXT")
            req = following
        return finish("PAGE_LIMIT")
