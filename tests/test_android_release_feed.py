import json
import threading
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import urlopen

import pytest

import android_release_feed as feed
import server


def test_cache_expires_and_failure_never_serves_old_candidates():
    now = [1000]
    attempts = []

    def load():
        attempts.append(now[0])
        if len(attempts) == 1:
            return [{"version_code": 1006}]
        raise feed.registry.RegistryError("upstream unavailable")

    cache = feed.ReleaseCandidateFeed(load, clock=lambda: now[0], wall_clock=lambda: now[0])
    verified = cache.read()
    assert verified == {"schema_version": 1, "state": "verified",
                        "candidates": [{"version_code": 1006}], "verified_at": 1000,
                        "expires_at": 1000 + feed.FRESH_SECONDS}
    now[0] += feed.FRESH_SECONDS - 1
    assert cache.read() == verified
    now[0] += 1
    assert cache.read() == feed.unknown_snapshot()
    assert cache.read() == feed.unknown_snapshot()
    assert len(attempts) == 2
    now[0] += feed.RETRY_SECONDS
    assert cache.read() == feed.unknown_snapshot()
    assert len(attempts) == 3


def test_concurrent_requests_share_one_refresh():
    started = threading.Event()
    release = threading.Event()

    def load():
        started.set()
        assert release.wait(5)
        return []

    cache = feed.ReleaseCandidateFeed(load)
    results = []
    worker = threading.Thread(target=lambda: results.append(cache.read()))
    worker.start()
    try:
        assert started.wait(5)
        assert cache.read() == feed.unknown_snapshot()
    finally:
        release.set()
        worker.join(timeout=5)
    assert results[0]["state"] == "verified"
    assert cache.read() == results[0]


def test_pagination_builds_own_next_url_and_refuses_to_truncate(monkeypatch):
    api = feed._GitHubRead()
    paths = []
    link = '<https://other.invalid/>; rel="next"'

    def get(path):
        paths.append(path)
        return ([len(paths)], link if len(paths) == 1 else "")

    monkeypatch.setattr(api, "_get", get)
    assert api("releases?per_page=100", pages=True) == [1, 2]
    assert paths == ["releases?per_page=100", "releases?per_page=100&page=2"]
    monkeypatch.setattr(api, "_get", lambda path: ([path], link))
    with pytest.raises(feed.registry.RegistryError, match="incomplete"):
        api("releases?per_page=100", pages=True)


def test_feed_http_is_opt_in_public_and_never_redirects_to_login(monkeypatch):
    monkeypatch.delenv("ARENA_ANDROID_RELEASE_FEED_ENABLED", raising=False)
    monkeypatch.setattr(server, "_android_release_feed", feed.ReleaseCandidateFeed(lambda: []))
    listener = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    thread = threading.Thread(target=listener.serve_forever)
    thread.start()
    url = f"http://127.0.0.1:{listener.server_port}{feed.ROUTE}"
    try:
        with pytest.raises(HTTPError) as disabled:
            urlopen(url, timeout=5)
        with disabled.value as response:
            assert response.code == 503
            assert json.load(response) == feed.unknown_snapshot()
        monkeypatch.setenv("ARENA_ANDROID_RELEASE_FEED_ENABLED", "1")
        with urlopen(url, timeout=5) as response:
            assert response.status == 200
            assert response.headers["Cache-Control"] == "no-store"
            assert json.load(response)["state"] == "verified"
        with pytest.raises(HTTPError) as invalid:
            urlopen(url + "?channel=latest", timeout=5)
        with invalid.value as response:
            assert response.code == 400
    finally:
        listener.shutdown()
        thread.join(timeout=5)
        listener.server_close()
