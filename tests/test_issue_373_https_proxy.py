"""#373: the public Worker routes behind real TLS and the real Arena Caddy.

The same production Handler and assertions as the loopback matrix, but every
request goes through an isolated Caddy with the production `reverse_proxy` site
and a temporary local CA. Skipped where Caddy is not installed. Phones and the
public certificate are outside these tests.
"""
from contextlib import closing
from http.client import HTTPConnection, HTTPSConnection
import json
import os
from pathlib import Path
import re
import shutil
import socket
import ssl
import subprocess
import time

import pytest

import server
import test_issue_373_http_route_matrix as matrix
from remote_worker_rate_policy import ROUTE_LIMITS
from test_issue_373_http_route_matrix import (  # noqa: F401  (the matrix, run again over TLS)
    PREFIX, WORKER, arena as loopback_arena, assert_refused, envelope, every_route,
    test_identity_budget_refuses_without_effect, test_invalid_credential_has_no_effect,
    test_peer_budget_refuses_before_parsing, test_revocation_after_first_check_stops_the_transaction,
    test_revocation_before_authentication_has_no_effect,
    test_unexpected_fields_and_nonce_are_refused_without_effect, test_valid_request_is_accepted,
)

HOST = "arena.invalid"
MODULE = Path(__file__).resolve().parents[1] / "deploy/caddy/ai-chess-arena.caddy"
pytestmark = pytest.mark.skipif(not shutil.which("caddy"), reason="Caddy unavailable")


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="module")
def edge(tmp_path_factory):
    """One Caddy for the module; its upstream is a fixed port given to each test server."""
    home = tmp_path_factory.mktemp("caddy")
    https_port, http_port, upstream = free_port(), free_port(), free_port()
    proxy = re.search(r"^\s*reverse_proxy (127\.0\.0\.1:8090)\s*$", MODULE.read_text(encoding="utf-8"), re.M)
    assert proxy, "production site changed; review these tests"
    config = home / "Caddyfile"
    config.write_text(f"""{{
    admin off
    skip_install_trust
    http_port {http_port}
    https_port {https_port}
}}
{HOST} {{
    bind 127.0.0.1
    tls internal
{proxy[0].strip().replace(proxy[1], f'127.0.0.1:{upstream}')}
}}
""", encoding="utf-8")
    env = {**os.environ, "HOME": str(home), "XDG_DATA_HOME": str(home), "XDG_CONFIG_HOME": str(home)}
    caddy = subprocess.Popen(["caddy", "run", "--config", str(config), "--adapter", "caddyfile"],
                             env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    root = home / "caddy/pki/authorities/local/root.crt"
    try:
        for _ in range(100):
            assert caddy.poll() is None, "isolated Caddy exited before TLS startup"
            try:
                context = ssl.create_default_context(cafile=root)
                connect(https_port, context).close()
                break
            except OSError:
                time.sleep(0.1)
        else:
            pytest.fail("isolated Caddy did not start")
        yield https_port, http_port, upstream, context
    finally:
        caddy.terminate()
        try:
            caddy.wait(timeout=5)
        except subprocess.TimeoutExpired:
            caddy.kill()
            caddy.wait(timeout=5)


def connect(port, context):
    """TLS to the local Caddy with the public name in SNI and certificate checks."""
    connection = HTTPSConnection(HOST, port, timeout=5, context=context)
    connection._create_connection = lambda address, *args, **kwargs: socket.create_connection(
        ("127.0.0.1", port), *args, **kwargs)
    connection.connect()
    return connection


@pytest.fixture
def arena(edge, monkeypatch, request):
    https_port, _, upstream, context = edge
    seen = []

    class FixedPort(matrix.ThreadingHTTPServer):
        def __init__(self, address, handler):
            super().__init__((address[0], upstream), handler)

    admit = server.Handler._read_worker_request

    def record(handler, path):
        seen.append((handler.client_address[0], handler.headers.get("X-Forwarded-For"),
                     handler.headers.get("X-Forwarded-Proto")))
        return admit(handler, path)

    monkeypatch.setattr(matrix, "ThreadingHTTPServer", FixedPort)
    monkeypatch.setattr(matrix, "HTTPConnection", lambda *args, **kwargs: connect(https_port, context))
    monkeypatch.setattr(server.Handler, "_read_worker_request", record)
    result = request.getfixturevalue("loopback_arena")
    result.seen, result.context, result.https_port = seen, context, https_port
    return result


JSON = ("Content-Type", "application/json")


def test_every_request_really_crossed_the_proxy(arena):
    assert arena.call("update-safety", envelope("update-safety", arena.token))[0] == 200
    assert arena.seen == [("127.0.0.1", "127.0.0.1", "https")]


@every_route
def test_malformed_http_is_refused_without_effect(arena, route):
    """Some of these are refused by Caddy, some by Arena; none has an effect."""
    payload = arena.prepare(route)
    body = json.dumps(payload).encode()
    length = ("Content-Length", str(len(body)))
    repeated = body[:-1] + b',"token":"x"}'
    oversized = body + b" " * (2049 - len(body))
    chunked = b"%x\r\n%s\r\n0\r\n\r\n" % (len(body), body)
    before = arena.rows()
    for name, data, headers, expected in (
        ("content type", body, [("Content-Type", "text/plain"), length], 415),
        # Caddy states an explicit zero length, which Arena refuses as a bad size.
        ("no length", b"", [JSON], 413),
        ("chunked", chunked, [JSON, ("Transfer-Encoding", "chunked")], 400),
        ("too large", oversized, [JSON, ("Content-Length", "2049")], 413),
        ("repeated key", repeated, [JSON, ("Content-Length", str(len(repeated)))], 400),
    ):
        answer = arena.raw(PREFIX + route, data, headers)
        assert answer[0] == expected, (name, answer)
        assert_refused(arena, before, answer, expected)
    assert_refused(arena, before, arena.raw(PREFIX + route + "?x=1", body, [JSON, length]), 400)


def exchange(arena, request):
    """Raw bytes over one TLS connection, until the proxy closes it."""
    with closing(socket.create_connection(("127.0.0.1", arena.https_port), timeout=5)) as plain, \
            arena.context.wrap_socket(plain, server_hostname=HOST) as tls:
        tls.sendall(request)
        reply = b""
        while part := tls.recv(65536):
            reply += part
    return reply


@pytest.mark.parametrize("framing", ["cl_te", "te_cl", "two_lengths"])
def test_ambiguous_framing_cannot_smuggle_a_second_request(arena, framing):
    """A request hidden in the body of another one must never reach Arena on its own."""
    hidden_body = json.dumps(arena.prepare("update-reserve")).encode()
    hidden = (f"POST {PREFIX}update-reserve HTTP/1.1\r\nHost: {HOST}\r\nContent-Type: application/json\r\n"
              f"Content-Length: {len(hidden_body)}\r\n\r\n").encode() + hidden_body
    if framing == "cl_te":
        body = b"0\r\n\r\n" + hidden
        extra = f"Content-Length: {len(body)}\r\nTransfer-Encoding: chunked\r\n"
    elif framing == "te_cl":
        body = b"%x\r\n%s\r\n0\r\n\r\n" % (len(hidden), hidden)
        extra = "Transfer-Encoding: chunked\r\nContent-Length: 4\r\n"
    else:
        body = hidden
        extra = f"Content-Length: 0\r\nContent-Length: {len(body)}\r\n"
    before = arena.rows()
    reply = exchange(arena, (f"POST {PREFIX}update-safety HTTP/1.1\r\nHost: {HOST}\r\n"
                             f"Content-Type: application/json\r\nConnection: close\r\n{extra}\r\n").encode() + body)
    assert re.match(rb"HTTP/1\.1 4\d\d ", reply), reply[:80]
    assert reply.count(b"HTTP/1.1 ") == 1
    assert arena.rows() == before


def test_forged_forwarding_headers_do_not_open_a_new_peer_budget(arena):
    """All phones share the proxy as their peer; a client cannot pick another one."""
    route = "update-safety"
    for _ in range(10 * ROUTE_LIMITS[route]):
        assert server._worker_rate_policy.route_peer[route].allow("127.0.0.1")
    for name in ("X-Forwarded-For", "X-Real-IP", "Forwarded"):
        assert arena.call(route, envelope(route, arena.token), [(name, "192.0.2.1")])[0] == 429


def test_plain_http_is_redirected_without_reaching_arena(arena, edge):
    body = json.dumps(arena.prepare("update-reserve")).encode()
    before, seen = arena.rows(), len(arena.seen)
    with closing(HTTPConnection("127.0.0.1", edge[1], timeout=5)) as conn:
        conn.request("POST", PREFIX + "update-reserve", body, {"Host": HOST, "Content-Type": "application/json"})
        response = conn.getresponse()
        assert response.status == 308
        assert response.getheader("Location").startswith(f"https://{HOST}")
    assert (arena.rows(), len(arena.seen)) == (before, seen)


def test_internal_ingest_routes_are_not_published(arena, monkeypatch):
    """They are unknown to the public server: a machine token opens nothing there."""
    monkeypatch.setattr(server.Handler, "authenticated_user", lambda self: None)
    payload = json.dumps({"worker_id": WORKER, "token": arena.token}).encode()
    before = arena.rows()
    for route in ("result", "job", "inference-job", "heartbeat", "label"):
        reply = exchange(arena, (f"POST /internal/remote-worker/{route} HTTP/1.1\r\nHost: {HOST}\r\n"
                                 f"Content-Type: application/json\r\nConnection: close\r\n"
                                 f"Content-Length: {len(payload)}\r\n\r\n").encode() + payload)
        assert reply.startswith(b"HTTP/1.1 401 "), (route, reply[:80])
    assert arena.rows() == before
    assert not arena.seen


def test_client_that_checks_certificates_refuses_another_authority(arena):
    before = len(arena.seen)
    with pytest.raises(ssl.SSLCertVerificationError):
        connect(arena.https_port, ssl.create_default_context())
    assert len(arena.seen) == before
