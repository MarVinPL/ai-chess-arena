"""Bounded public projection of the official Android release registry.

GitHub Actions validates the registry and publishes the candidates as one file
(worker-release-index.yml, #917). The Arena reads that file with an ordinary
download, not with dozens of GitHub API calls, and keeps working from the copy
on this server when GitHub does not answer.
"""
import json
import threading
import time
from http.client import HTTPException
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from tools import android_release_registry as registry


ROUTE = "/api/android-worker/release-candidates/v1"
FRESH_SECONDS = 1800
RETRY_SECONDS = 300
MAX_FEED_BYTES = 256 * 1024
REFRESH_SECONDS = 20

PUBLISHED_URL = (f"https://github.com/{registry.REPOSITORY}/releases/download/"
                 "worker-index/android-candidates.json")
# Written by scripts/worker_release_mirror.py on the Arena server.
MIRROR_FILE = Path("/var/www/arena-releases/android-candidates.json")
_ASSET_HOSTS = {"release-assets.githubusercontent.com", "objects.githubusercontent.com"}


class _AssetRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urlsplit(newurl)
        if target.scheme != "https" or target.netloc not in _ASSET_HOSTS:
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def verified_candidates(api, immutable_id, creation_id):
    """Full registry validation; needs an API budget, so it runs in Actions."""
    registry.require(immutable_id != creation_id, "missing registry rulesets")
    registry.verify_protection(api, immutable_id, writing=False, exact=True)
    creation = registry.read_registry_ruleset(api, creation_id, "ANDROID_RELEASE_CREATION_RULESET_ID")
    registry.require(creation.get("rules") == [{"type": "creation"}],
                     "registry tag creation is not restricted")
    if "bypass_actors" in creation:
        registry.require(creation["bypass_actors"] == [
            {"actor_id": registry.REGISTRY_APP_ID, "actor_type": "Integration", "bypass_mode": "always"},
        ], "unexpected registry ruleset bypass actors")
    return registry.release_candidates(api)


def parse_candidates(payload):
    """Validate the published file; the app checks every record again."""
    registry.require(len(payload) <= MAX_FEED_BYTES, "oversized release candidate file")
    data = registry.strict_json(payload.decode("utf-8"))
    registry.require(isinstance(data, dict) and data.keys() == {"schema_version", "generated_at", "candidates"}
                     and data["schema_version"] == 1 and isinstance(data["candidates"], list),
                     "invalid release candidate file")
    rows = [registry.validate_release_metadata(row) for row in data["candidates"]]
    codes = [row["version_code"] for row in rows]
    registry.require(codes == sorted(set(codes)), "release candidates are not in versionCode order")
    return rows


def _download():
    deadline = time.monotonic() + REFRESH_SECONDS
    request = Request(PUBLISHED_URL, headers={"User-Agent": "ai-chess-arena-release-candidates"})
    with build_opener(_AssetRedirect()).open(request, timeout=5) as response:
        payload = bytearray()
        while len(payload) <= MAX_FEED_BYTES:
            registry.require(time.monotonic() < deadline, "release candidate download timed out")
            chunk = response.read1(65536)
            if not chunk:
                break
            payload.extend(chunk)
    return bytes(payload)


def _load_candidates():
    try:
        return parse_candidates(_download())
    except (OSError, ValueError, HTTPException, registry.RegistryError):
        return parse_candidates(MIRROR_FILE.read_bytes())


def unknown_snapshot():
    return {"schema_version": 1, "state": "unknown", "candidates": [],
            "verified_at": None, "expires_at": None}


class ReleaseCandidateFeed:
    def __init__(self, load=_load_candidates, clock=time.monotonic, wall_clock=time.time):
        self._load = load
        self._clock = clock
        self._wall_clock = wall_clock
        self._lock = threading.Lock()
        self._snapshot = None
        self._fresh_until = 0
        self._retry_after = 0

    def read(self):
        if not self._lock.acquire(blocking=False):
            return unknown_snapshot()
        try:
            now = self._clock()
            if (self._snapshot is not None and now < self._fresh_until
                    and self._wall_clock() < self._snapshot["expires_at"]):
                return self._snapshot
            if now < self._retry_after:
                return unknown_snapshot()
            self._snapshot = None
            try:
                candidates = self._load()
                verified_at = int(self._wall_clock())
                snapshot = {"schema_version": 1, "state": "verified", "candidates": candidates,
                            "verified_at": verified_at, "expires_at": verified_at + FRESH_SECONDS}
                registry.require(len(json.dumps(snapshot, ensure_ascii=False).encode("utf-8"))
                                 <= MAX_FEED_BYTES, "oversized release candidate feed")
            except (OSError, ValueError, LookupError, TypeError, AttributeError,
                    RecursionError, HTTPException, registry.RegistryError):
                self._retry_after = self._clock() + RETRY_SECONDS
                return unknown_snapshot()
            self._snapshot = snapshot
            self._fresh_until = self._clock() + FRESH_SECONDS
            return snapshot
        finally:
            self._lock.release()
