"""Bounded public projection of the official Android release registry."""
import json
import os
import re
import threading
import time
from http.client import HTTPException
from urllib.request import HTTPRedirectHandler, Request, build_opener

from tools import android_release_registry as registry


ROUTE = "/api/android-worker/release-candidates/v1"
FRESH_SECONDS = 1800
RETRY_SECONDS = 300
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_FEED_BYTES = 256 * 1024
MAX_PAGES = 5
REFRESH_SECONDS = 20

_API_BASE = f"https://api.github.com/repos/{registry.REPOSITORY}/"
_NEXT_LINK = re.compile(r'<[^>]+>;\s*rel="next"')


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _GitHubRead:
    """One bounded batch of GETs to the pinned repository."""

    def __init__(self):
        self.open = build_opener(_NoRedirect()).open
        self.deadline = time.monotonic() + REFRESH_SECONDS
        self.headers = {"Accept": "application/vnd.github+json",
                        "User-Agent": "ai-chess-arena-release-candidates"}
        token = os.environ.get("ARENA_ANDROID_RELEASE_FEED_GITHUB_TOKEN")
        if token:
            self.headers["Authorization"] = f"Bearer {token}"

    def _time_left(self):
        remaining = self.deadline - time.monotonic()
        registry.require(remaining > 0, "release registry refresh timed out")
        return remaining

    def _get(self, route):
        request = Request(_API_BASE + route, headers=self.headers)
        with self.open(request, timeout=min(5, self._time_left())) as response:
            payload = bytearray()
            while True:
                self._time_left()
                chunk = response.read1(min(65536, MAX_RESPONSE_BYTES + 1 - len(payload)))
                if not chunk:
                    break
                payload.extend(chunk)
                registry.require(len(payload) <= MAX_RESPONSE_BYTES, "oversized GitHub response")
            return registry.strict_json(payload.decode("utf-8")), response.headers.get("Link", "")

    def __call__(self, route, *, pages=False):
        result, links = self._get(route)
        if not pages:
            return result
        entries = []
        separator = "&" if "?" in route else "?"
        for page in range(2, MAX_PAGES + 2):
            registry.require(isinstance(result, list), "invalid GitHub page")
            entries.extend(result)
            if not _NEXT_LINK.search(links):
                return entries
            registry.require(page <= MAX_PAGES, "incomplete GitHub listing")
            # Construct the next GET locally. Never follow a Link URL.
            result, links = self._get(f"{route}{separator}page={page}")
        raise registry.RegistryError("incomplete GitHub listing")


def _load_candidates():
    api = _GitHubRead()
    immutable_id = os.environ.get("ANDROID_RELEASE_RULESET_ID", "")
    creation_id = os.environ.get("ANDROID_RELEASE_CREATION_RULESET_ID", "")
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
