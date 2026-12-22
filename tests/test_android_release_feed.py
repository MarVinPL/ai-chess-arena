import json
import threading
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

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


def candidate(code=1014, version="0.1.13"):
    sha = "a" * 40
    request = feed.registry.release_identity("906", sha, sha, version, "Latest", "1")
    row = dict.fromkeys(("signed_apk_sha256", "unsigned_apk_sha256", "build_fingerprint",
                         "provenance_sha256", "checksum_sha256"), "b" * 64)
    row |= dict.fromkeys(("release_id", "asset_size", "run_id", "run_attempt", "job_id", "artifact_id",
                          "sequence", "checksum_size", "provenance_size", "asset_id"), 1)
    return row | {
        "provenance_asset_id": 2, "checksum_asset_id": 3, "source_pr": 906, "source_sha": sha,
        "workflow_sha": sha, "version_name": version, "version_code": code, "channel": "Latest",
        "release_tag": request["release_tag"], "asset_name": f"ai-chess-arena-worker-v{version}-arm64.apk",
        "release_operation_id": feed.registry.release_operation_id(request, code),
        "schema_version": 1, "state": "PUBLISHED", "repository": feed.registry.REPOSITORY,
        "certificate_sha256": feed.registry.CERTIFICATE, "package_id": feed.registry.PACKAGE,
        "abi": "arm64-v8a"}


def published(*rows):
    return json.dumps({"schema_version": 1, "generated_at": "2026-12-22T12:00:00Z",
                       "candidates": list(rows)}).encode()


def test_published_file_is_validated_record_by_record():
    old, new = candidate(1013, "0.1.12"), candidate()
    assert feed.parse_candidates(published(old, new)) == [old, new]
    assert feed.parse_candidates(published()) == []
    for payload in (published(new, old), published(new, new), published(new | {"asset_name": "x.apk"}),
                    published(new | {"certificate_sha256": "c" * 64}), b"[]", b"not json",
                    published().replace(b": 1", b": 2"), b" " * (feed.MAX_FEED_BYTES + 1)):
        with pytest.raises((ValueError, feed.registry.RegistryError)):
            feed.parse_candidates(payload)


def test_copy_on_this_server_is_used_only_when_github_fails(tmp_path, monkeypatch):
    mirror = tmp_path / "android-candidates.json"
    mirror.write_bytes(published(candidate(1013, "0.1.12")))
    monkeypatch.setattr(feed, "MIRROR_FILE", mirror)
    monkeypatch.setattr(feed, "_download", lambda: published(candidate()))
    assert [row["version_code"] for row in feed._load_candidates()] == [1014]

    def offline():
        raise URLError("offline")

    for broken in (offline, lambda: b"<html>"):
        monkeypatch.setattr(feed, "_download", broken)
        assert [row["version_code"] for row in feed._load_candidates()] == [1013]
    mirror.unlink()
    assert feed.ReleaseCandidateFeed().read() == feed.unknown_snapshot()


def test_download_follows_only_github_asset_hosts():
    redirect = feed._AssetRedirect()
    request = Request(feed.PUBLISHED_URL)
    follow = lambda url: redirect.redirect_request(request, None, 302, "", {}, url)  # noqa: E731
    assert follow("https://release-assets.githubusercontent.com/a") is not None
    for url in ("http://release-assets.githubusercontent.com/a", "https://evil.test/a",
                "https://release-assets.githubusercontent.com@evil.test/a"):
        assert follow(url) is None


def test_registry_protection_is_checked_before_publishing(monkeypatch):
    monkeypatch.setattr(feed.registry, "verify_protection", lambda *_a, **_k: None)
    monkeypatch.setattr(feed.registry, "release_candidates", lambda _api: ["row"])
    rule = {"rules": [{"type": "creation"}]}
    monkeypatch.setattr(feed.registry, "read_registry_ruleset", lambda *_a: rule)
    assert feed.verified_candidates(None, "1", "2") == ["row"]
    for changed in ({"rules": []}, rule | {"bypass_actors": []}):
        monkeypatch.setattr(feed.registry, "read_registry_ruleset", lambda *_a, value=changed: value)
        with pytest.raises(feed.registry.RegistryError):
            feed.verified_candidates(None, "1", "2")
    with pytest.raises(feed.registry.RegistryError):
        feed.verified_candidates(None, "1", "1")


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
