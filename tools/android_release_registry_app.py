"""VPS-only transport for create-only Android release registry writes."""

import base64
import json
from pathlib import Path
import re
import stat
import subprocess
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


INSTALLATION_ID = 187647091
REPOSITORY_ID = 1455990629
REPOSITORY = "MarVinPL/ai-chess-arena"
KEY_PATH = Path("/etc/arena-release-registry/github-app.pem")
TAG_PREFIX = "android-release-code/"
SHA = re.compile(r"[0-9a-f]{40}")
CODE = r"[1-9][0-9]{0,8}"
OPERATION_KEY = r"op-([0-9a-f]{64})-(.+)"
LIFECYCLE_KEY = rf"(?:built|verified|signed|publish|published|sign-intent-[1-9][0-9]{{0,19}})-{CODE}"
TAG = re.compile(TAG_PREFIX + rf"(?:baseline|(?:allocation-)?{CODE}|{LIFECYCLE_KEY}|"
                 rf"op-[0-9a-f]{{64}}-(?:{LIFECYCLE_KEY}|reusable-{CODE}))")
PERMISSIONS = {"contents": "write", "metadata": "read"}


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class RegistryGitHubHTTPError(ValueError):
    def __init__(self, path, status):
        self.stage = {"git/tags": "create-tag-object", "git/refs": "create-reference"}.get(
            "/".join(path.split("/")[-2:]), "installation-token")
        self.status = status
        super().__init__(f"GitHub registry {self.stage} returned HTTP {status}")


def _github_post(path, bearer, body):
    request = Request(
        "https://api.github.com/" + path,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": "Bearer " + bearer,
            "Content-Type": "application/json",
            "User-Agent": "Arena-Release-Registry",
            "X-GitHub-Api-Version": "2026-03-10",
        },
        method="POST",
    )
    try:
        with build_opener(ProxyHandler({}), _NoRedirect()).open(request, timeout=15) as result:
            if result.status != 201:
                raise ValueError("unexpected GitHub create response")
            payload = json.load(result)
    except HTTPError as error:
        raise RegistryGitHubHTTPError(path, error.code) from None
    except (URLError, TimeoutError, json.JSONDecodeError):
        raise ValueError("GitHub registry create did not return valid JSON") from None
    if not isinstance(payload, dict):
        raise ValueError("unexpected GitHub create response")
    return payload


def _app_jwt(app_id, key_path=None):
    if key_path is None:
        key_path = KEY_PATH
        for path, kind, mode in ((key_path.parent, stat.S_IFDIR, 0o700),
                                 (key_path, stat.S_IFREG, 0o600)):
            info = path.lstat()
            if (stat.S_IFMT(info.st_mode), stat.S_IMODE(info.st_mode), info.st_uid, info.st_gid) != (
                kind, mode, 0, 0
            ):
                raise ValueError("unsafe registry App key path")

    def encode(data):
        return base64.urlsafe_b64encode(data).rstrip(b"=")

    now = int(time.time())
    header = json.dumps({"alg": "RS256", "typ": "JWT"}).encode("ascii")
    claims = json.dumps({"iat": now - 60, "exp": now + 240, "iss": str(app_id)}).encode("ascii")
    payload = encode(header) + b"." + encode(claims)
    try:
        signature = subprocess.run(
            ["/usr/bin/openssl", "dgst", "-sha256", "-sign", str(key_path)],
            input=payload, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            check=True, timeout=10,
        ).stdout
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        raise ValueError("could not sign registry App JWT") from None
    return (payload + b"." + encode(signature)).decode("ascii")


class RegistryAppWriter:
    """Send only paired annotated tag and reference creations for this registry."""

    def __init__(self, app_id, *, key_path=None):
        self.app_id = app_id
        self.key_path = key_path
        self._pending_ref = None

    def _installation_token(self):
        grant = _github_post(
            f"app/installations/{INSTALLATION_ID}/access_tokens",
            _app_jwt(self.app_id, self.key_path),
            {"repository_ids": [REPOSITORY_ID], "permissions": PERMISSIONS},
        )
        repositories = grant.get("repositories")
        token = grant.get("token")
        if (grant.get("permissions") != PERMISSIONS
                or not isinstance(repositories, list) or len(repositories) != 1
                or not isinstance(repositories[0], dict)
                or repositories[0].get("id") != REPOSITORY_ID
                or repositories[0].get("full_name") != REPOSITORY
                or not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", token)):
            raise ValueError("unexpected registry installation token scope")
        return token

    def write(self, route, body):
        if route == "git/tags":
            self._pending_ref = None
            if (set(body) != {"tag", "message", "object", "type"}
                    or not isinstance(body["tag"], str) or not TAG.fullmatch(body["tag"])
                    or (self.key_path is not None and "-reusable-" in body["tag"])
                    or not isinstance(body["message"], str)
                    or not isinstance(body["object"], str) or not SHA.fullmatch(body["object"])
                    or body["type"] != "commit"):
                raise ValueError("invalid annotated registry tag request")
            token = self._installation_token()
            result = _github_post(f"repos/{REPOSITORY}/git/tags", token, body)
            sha = result.get("sha")
            if result.get("tag") != body["tag"] or not isinstance(sha, str) or not SHA.fullmatch(sha):
                raise ValueError("unexpected annotated registry tag response")
            self._pending_ref = ({"ref": f"refs/tags/{body['tag']}", "sha": sha}, token)
            return result
        if route == "git/refs" and self._pending_ref is not None:
            expected, token = self._pending_ref
            self._pending_ref = None
            if body == expected:
                return _github_post(f"repos/{REPOSITORY}/git/refs", token, expected)
        raise ValueError("registry write is outside the authorized tag pair")
