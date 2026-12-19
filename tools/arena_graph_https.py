"""AG-01.9: read-only HTTPS transport and per-page collector for the AG-01 contract.

Only GET to https://api.github.com for requests that pass ``verify``. No redirects,
no proxies, no retries beyond the AG-01 rule, no token in argv, environment, logs,
exceptions or results. The token is read from the systemd credential directory.
"""
from dataclasses import dataclass, field
from datetime import datetime, timezone
import http.client
import json
import os
import re
import ssl
import time

from tools.arena_graph_offline import (
    FILES_LIMIT, MAX_ATTEMPTS, MAX_BYTES, MAX_PAGES, ORIGIN, RULES, Denied, Operation,
    _pagination_step, request, verify,
)

HOST = "api.github.com"
API_VERSION = "2022-11-28"
USER_AGENT = "arena-graph-readonly"
TIMEOUT_SECONDS = 10
CREDENTIAL_NAME = "github-token"
TOKEN_PATTERN = r"[A-Za-z0-9_.-]{20,1024}"  # installation tokens may be ~400 chars with . and -
MIN_INTERVAL_SECONDS = 0.9  # <= 4000 requests/hour
RATE_FLOOR = 200


class CredentialError(ValueError):
    """Fixed code only; never contains the path contents or the token."""


APP_KEY_NAME = "github-app-key"
APP_PERMISSIONS = {"metadata": "read", "issues": "read", "pull_requests": "read"}
REPO_NAME = "ai-chess-arena"
REFRESH_MARGIN_SECONDS = 300


def _rs256_jwt(app_id, key_pem, now):
    """Sign the 9-minute App JWT. PyJWT/cryptography come from Debian packages."""
    import jwt  # noqa: PLC0415 - optional dependency, only for live App credentials
    return jwt.encode({"iat": int(now) - 60, "exp": int(now) + 540, "iss": str(app_id)},
                      key_pem, algorithm="RS256")


class AppTokenSource:
    """GitHub App installation tokens (1 h), minted on demand and refreshed before expiry.

    The only non-GET request in AG-01: POST /app/installations/{id}/access_tokens with
    repository and permissions narrowed to read-only on this repository.
    """

    def __init__(self, app_id, installation_id, key_pem, *, connection_factory=None,
                 clock=time.time, signer=_rs256_jwt):
        if (type(app_id) is not int or type(installation_id) is not int or app_id < 1
                or installation_id < 1 or type(key_pem) is not bytes
                or not key_pem.startswith(b"-----BEGIN") or len(key_pem) > 8192):
            raise CredentialError("CREDENTIAL_INVALID") from None
        self._app_id = app_id
        self._installation_id = installation_id
        self.__key = key_pem
        self._factory = connection_factory or _default_connection
        self._clock = clock
        self._signer = signer
        self.__token = None
        self._expires = 0.0
        self.mints = 0

    def __repr__(self):
        return f"AppTokenSource(app_id={self._app_id}, mints={self.mints})"

    def token(self):
        if self.__token is None or self._clock() >= self._expires - REFRESH_MARGIN_SECONDS:
            self._mint()
        return self.__token

    def _mint(self):
        try:
            assertion = self._signer(self._app_id, self.__key, self._clock())
        except Exception:  # noqa: BLE001 - never leak key material or library messages
            raise CredentialError("CREDENTIAL_INVALID") from None
        body = json.dumps({"repositories": [REPO_NAME], "permissions": APP_PERMISSIONS},
                          sort_keys=True).encode("utf-8")
        connection = None
        try:
            connection = self._factory(HOST, 443, TIMEOUT_SECONDS, tls_context())
            connection.request("POST", f"/app/installations/{self._installation_id}/access_tokens",
                               body=body, headers={
                                   "Accept": "application/vnd.github+json",
                                   "Authorization": "Bearer " + assertion,
                                   "Content-Type": "application/json",
                                   "User-Agent": USER_AGENT,
                                   "X-GitHub-Api-Version": API_VERSION,
                               })
            resp = connection.getresponse()
            status = resp.status
            raw = resp.read(65537)
        except (TimeoutError, OSError, http.client.HTTPException, ssl.SSLError, ValueError):
            raise CredentialError("CREDENTIAL_UNAVAILABLE") from None
        finally:
            if connection is not None:
                try:
                    connection.close()
                except Exception:  # noqa: BLE001
                    pass
        if status != 201 or len(raw) > 65536:
            raise CredentialError("CREDENTIAL_UNAVAILABLE") from None
        try:
            doc = json.loads(raw.decode("utf-8"))
            token = doc["token"]
            expires = datetime.strptime(doc["expires_at"], "%Y-%m-%dT%H:%M:%SZ").replace(
                tzinfo=timezone.utc).timestamp()
            permissions = doc["permissions"]
            repos = [r.get("name") for r in doc.get("repositories", [])]
        except (ValueError, KeyError, TypeError, AttributeError, UnicodeError):
            raise CredentialError("CREDENTIAL_UNAVAILABLE") from None
        if (type(token) is not str or re.fullmatch(TOKEN_PATTERN, token) is None
                or permissions != APP_PERMISSIONS or repos != [REPO_NAME]):
            raise CredentialError("CREDENTIAL_SCOPE") from None
        self.__token = token
        self._expires = expires
        self.mints += 1


def load_app_source(environ=None):
    """App ID / installation ID from the unit environment, key from LoadCredential."""
    environ = os.environ if environ is None else environ
    ids = [environ.get("ARENA_GRAPH_APP_ID"), environ.get("ARENA_GRAPH_INSTALLATION_ID")]
    if any(type(v) is not str or re.fullmatch(r"[1-9][0-9]{0,15}", v) is None for v in ids):
        raise CredentialError("CREDENTIAL_MISSING") from None
    directory = environ.get("CREDENTIALS_DIRECTORY")
    if type(directory) is not str or not directory.startswith("/"):
        raise CredentialError("CREDENTIAL_MISSING") from None
    try:
        with open(os.path.join(directory, APP_KEY_NAME), "rb") as handle:
            key = handle.read(8193)
    except OSError:
        raise CredentialError("CREDENTIAL_MISSING") from None
    return AppTokenSource(int(ids[0]), int(ids[1]), key)


def load_token(environ=None, max_bytes=1025):
    """Read the token from $CREDENTIALS_DIRECTORY/github-token (systemd LoadCredential)."""
    environ = os.environ if environ is None else environ
    directory = environ.get("CREDENTIALS_DIRECTORY")
    if type(directory) is not str or not directory.startswith("/"):
        raise CredentialError("CREDENTIAL_MISSING") from None
    try:
        with open(os.path.join(directory, CREDENTIAL_NAME), "rb") as handle:
            raw = handle.read(max_bytes + 1)
    except OSError:
        raise CredentialError("CREDENTIAL_MISSING") from None
    if len(raw) > max_bytes:
        raise CredentialError("CREDENTIAL_INVALID") from None
    try:
        token = raw.decode("ascii").removesuffix("\n")
    except UnicodeError:
        raise CredentialError("CREDENTIAL_INVALID") from None
    if re.fullmatch(TOKEN_PATTERN, token) is None:
        raise CredentialError("CREDENTIAL_INVALID") from None
    return token


@dataclass(frozen=True, repr=False)
class LiveResponse:
    status: int | None = None
    body: str = field(default="", repr=False)
    link: str = field(default="", repr=False)
    timeout: bool = False
    oversize: bool = False
    rate_remaining: int | None = None

    def __repr__(self):
        return (f"LiveResponse(status={self.status!r}, timeout={self.timeout!r}, "
                f"oversize={self.oversize!r}, rate_remaining={self.rate_remaining!r})")


def _default_connection(host, port, timeout, context):
    return http.client.HTTPSConnection(host, port, timeout=timeout, context=context)


def tls_context():
    context = ssl.create_default_context()
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context


class HttpsTransport:
    """Sends only verified AG-01 requests; one connection per request, never redirects."""

    def __init__(self, token, *, connection_factory=_default_connection,
                 clock=time.monotonic, sleep=time.sleep, min_interval=MIN_INTERVAL_SECONDS):
        if type(token) is AppTokenSource:
            self.__source = token
        elif type(token) is str and re.fullmatch(TOKEN_PATTERN, token) is not None:
            self.__source = None
        else:
            raise CredentialError("CREDENTIAL_INVALID") from None
        self.__token = token if self.__source is None else None
        self._factory = connection_factory
        self._clock = clock
        self._sleep = sleep
        self._interval = min_interval
        self._last = None
        self._calls = []

    def __repr__(self):
        return f"HttpsTransport(calls={len(self._calls)})"

    @property
    def calls(self):
        return tuple(self._calls)

    def _pace(self):
        now = self._clock()
        if self._last is not None and now - self._last < self._interval:
            self._sleep(self._interval - (now - self._last))
            now = self._clock()
        self._last = now

    def send(self, req):
        verify(req)
        if not req.url.startswith(ORIGIN + "/"):
            raise Denied("REQUEST_DENIED") from None
        self._pace()
        self._calls.append(req)
        path = req.url[len(ORIGIN):]
        connection = None
        try:
            connection = self._factory(HOST, 443, TIMEOUT_SECONDS, tls_context())
            connection.request("GET", path, headers={
                "Accept": "application/vnd.github+json",
                "Authorization": "Bearer " + (self.__token or self.__source.token()),
                "User-Agent": USER_AGENT,
                "X-GitHub-Api-Version": API_VERSION,
            })
            resp = connection.getresponse()
            status = resp.status
            link = resp.getheader("Link") or ""
            remaining = resp.getheader("X-RateLimit-Remaining")
            raw = resp.read(MAX_BYTES + 1)
        except (TimeoutError, OSError, http.client.HTTPException, ssl.SSLError):
            return LiveResponse(timeout=True)
        finally:
            if connection is not None:
                try:
                    connection.close()
                except Exception:  # noqa: BLE001 - closing must not leak details
                    pass
        rate = int(remaining) if type(remaining) is str and remaining.isdigit() else None
        if len(raw) > MAX_BYTES:
            return LiveResponse(status=status, oversize=True, rate_remaining=rate)
        try:
            body = raw.decode("utf-8")
        except UnicodeError:
            return LiveResponse(status=status, oversize=True, rate_remaining=rate)
        return LiveResponse(status=status, body=body, link=link, rate_remaining=rate)


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("JSON_INVALID")
        result[key] = value
    return result


def _constant(_):
    raise ValueError("JSON_INVALID")


def _node_ref(issue, repo_url, repo_id):
    """Minimal NodeRef from an issue object; unknown repository -> None."""
    if type(issue) is not dict or type(issue.get("number")) is not int:
        return None
    if issue.get("repository_url") == repo_url:
        return {"repo_id": repo_id, "number": issue["number"]}
    repository = issue.get("repository")
    if type(repository) is dict and type(repository.get("id")) is int:
        return {"repo_id": repository["id"], "number": issue["number"]}
    return None


def project(operation, row, repo_id):
    """Closed F04 projection; drops every free-text field (title, body, patch, ...)."""
    if type(row) is not dict:
        raise ValueError("JSON_INVALID")
    get = row.get
    op = operation.value
    repo_url = ORIGIN + "/repos/MarVinPL/ai-chess-arena"
    if op == "E01":
        return {"id": get("id"), "full_name": get("full_name")}
    if op in ("E02", "E04"):
        return {"id": get("id"), "number": get("number"), "is_pr": "pull_request" in row,
                "state": get("state"), "updated_at": get("updated_at")}
    if op in ("E03", "E05"):
        return {"id": get("id"), "number": get("number"), "state": get("state"),
                "updated_at": get("updated_at"), "draft": get("draft")}
    if op == "E06":
        return {"id": get("id"), "updated_at": get("updated_at")}
    if op == "E07":
        source = get("source") if type(get("source")) is dict else {}
        return {"id": get("id"), "event": get("event"), "created_at": get("created_at"),
                "target": _node_ref(source.get("issue"), repo_url, repo_id)}
    if op in ("E08", "E09"):
        return {"id": get("id"), "name": get("name"), "color": get("color")}
    if op in ("E10", "E11", "E12", "E14"):
        return {"target": _node_ref(row, repo_url, repo_id)}
    if op == "E13":
        return {"filename": get("filename"), "status": get("status"), "blob_sha": get("sha"),
                "previous_filename": get("previous_filename")}
    raise ValueError("JSON_INVALID")


def decode_rows(body, operation, repo_id, projector=None):
    value = json.loads(body, object_pairs_hook=_pairs, parse_constant=_constant)
    listed = RULES[operation].listed
    rows = value if listed else [value]
    if type(rows) is not list:
        raise ValueError("JSON_INVALID")
    projector = project if projector is None else projector
    return [projector(operation, row, repo_id) for row in rows]


@dataclass(frozen=True)
class PageEvidence:
    page: int | None
    attempts: tuple
    result: str
    next_page: int | None
    declared_last: int | None
    records: tuple = field(repr=False)
    rate_remaining: int | None = None


def collect_pages(transport, operation, *, repo_id, number=None, state=None,
                  rate_floor=RATE_FLOOR, per_page=100, projector=None):
    """Collect one scope page by page; returns (pages, final_reason). Only HttpsTransport.

    ``projector`` (default ``project``) may only narrow or extend the closed projection;
    ``per_page`` is validated by ``request`` (1..100).
    """
    if type(transport) is not HttpsTransport:
        raise Denied("REQUEST_DENIED") from None
    listed = RULES[operation].listed
    req = request(operation, number=number, per_page=per_page if listed else None,
                  state=("all" if state is None else state) if RULES[operation].state else None)
    pages, known_last, count = [], None, 0
    while len(pages) < MAX_PAGES:
        attempts = []
        for attempt in range(MAX_ATTEMPTS):
            try:
                resp = transport.send(req)
            except Denied:
                pages.append(PageEvidence(req.page, tuple(attempts), "REQUEST_DENIED", None, None, ()))
                return pages, "REQUEST_DENIED"
            if resp.timeout:
                attempts.append((None, "TIMEOUT"))
                pages.append(PageEvidence(req.page, tuple(attempts), "TIMEOUT", None, None, ()))
                return pages, "TIMEOUT"
            attempts.append((resp.status, "HTTP"))
            if resp.status == 429 or (type(resp.status) is int and 500 <= resp.status <= 599):
                if attempt + 1 == MAX_ATTEMPTS:
                    pages.append(PageEvidence(req.page, tuple(attempts), "RETRY_LIMIT", None, None, ()))
                    return pages, "RETRY_LIMIT"
                continue
            break

        def stop(code, records=()):
            pages.append(PageEvidence(req.page, tuple(attempts), code, None, None, tuple(records),
                                      resp.rate_remaining))
            return pages, code

        if type(resp.status) is not int:
            return stop("STATUS_INVALID")
        if resp.status != 200:
            return stop("REDIRECT_DENIED" if 300 <= resp.status < 400 else "HTTP_DENIED")
        if resp.oversize:
            return stop("JSON_INVALID")
        try:
            rows = decode_rows(resp.body, operation, repo_id, projector)
        except (ValueError, RecursionError, OverflowError):
            return stop("JSON_INVALID")
        if req.per_page is not None and len(rows) > req.per_page:
            return stop("PAGE_SIZE_INVALID")
        count += len(rows)
        if operation is Operation.E13 and count >= FILES_LIMIT:
            return stop("FILES_LIMIT", rows)
        try:
            following, known_last = _pagination_step(req, resp.link, known_last)
        except Denied:
            return stop("LINK_DENIED", rows)
        if following is not None and not rows:
            return stop("EMPTY_PAGE_WITH_NEXT")
        pages.append(PageEvidence(req.page, tuple(attempts), "OK",
                                  following.page if following else None,
                                  known_last if 'rel="last"' in resp.link else None,
                                  tuple(rows), resp.rate_remaining))
        if following is None:
            return pages, "END"
        if resp.rate_remaining is not None and resp.rate_remaining < rate_floor:
            return pages, "RATE_FLOOR"
        req = following
    return pages, "PAGE_LIMIT"


QUALIFICATION_PLAN = (
    ("E01", None), ("E02", None), ("E03", None), ("E08", None), ("E04", 704),
    ("E09", 706), ("E10", 704), ("E11", 706), ("E12", 706), ("E14", 706), ("E13", 712),
)


def qualify(transport, repo_id=None):
    """One-off live qualification: fixed read-only plan, safe summary only (no records)."""
    summary = []
    for op_name, number in QUALIFICATION_PLAN:
        operation = Operation(op_name)
        pages, reason = collect_pages(transport, operation, repo_id=repo_id or 0, number=number)
        if operation is Operation.E01 and reason == "END" and pages and pages[0].records:
            rid = pages[0].records[0].get("id")
            repo_id = rid if type(rid) is int else repo_id
        summary.append({
            "op": op_name, "number": number, "reason": reason,
            "pages": [{"page": p.page, "result": p.result, "attempts": [list(a) for a in p.attempts],
                       "next_page": p.next_page, "declared_last": p.declared_last,
                       "records": len(p.records)} for p in pages],
            "records": sum(len(p.records) for p in pages),
            "rate_remaining": pages[-1].rate_remaining if pages else None,
        })
    return {"schema": "AG01-QUALIFY-V1", "requests": len(transport.calls), "scopes": summary}


def _emit(document):
    os.write(1, (json.dumps(document, sort_keys=True) + "\n").encode("utf-8"))


def main():
    try:
        source = (load_app_source() if os.environ.get("ARENA_GRAPH_APP_ID")
                  else load_token())
        transport = HttpsTransport(source)
    except CredentialError as exc:
        _emit({"schema": "AG01-QUALIFY-V1", "error": str(exc)})
        return 2
    try:
        _emit(qualify(transport))
    except CredentialError as exc:
        _emit({"schema": "AG01-QUALIFY-V1", "error": str(exc), "requests": len(transport.calls)})
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
