"""Request a paired registry write from the isolated VPS process."""

import hashlib
import json
import os
from urllib.error import URLError
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


WRITE_PATH = "/android-release-registry/v1/records"
MAX_BODY_BYTES = 16384


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def audience(body):
    return "arena-android-release-registry:" + hashlib.sha256(body).hexdigest()


def encode_record(key, target, record):
    body = json.dumps({"key": key, "target": target, "record": record},
                      separators=(",", ":"), sort_keys=True).encode("utf-8")
    if len(body) > MAX_BODY_BYTES:
        raise ValueError("registry request is too large")
    return body


def _request_json(request):
    try:
        with build_opener(ProxyHandler({}), NoRedirect()).open(request, timeout=60) as response:
            result = json.loads(response.read(MAX_BODY_BYTES + 1))
    except (URLError, TimeoutError, ValueError):
        raise ValueError("registry writer request failed") from None
    if not isinstance(result, dict):
        raise ValueError("invalid registry writer response")
    return result


def _oidc_token(expected_audience):
    source = urlsplit(os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL", ""))
    credential = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "")
    if (source.scheme != "https" or not source.hostname
            or not source.hostname.endswith(".actions.githubusercontent.com")
            or source.username or source.password or source.port not in (None, 443)
            or source.fragment or not credential):
        raise ValueError("GitHub Actions OIDC configuration is missing or invalid")
    query = [(key, value) for key, value in parse_qsl(source.query) if key != "audience"]
    query.append(("audience", expected_audience))
    url = urlunsplit(source._replace(query=urlencode(query)))
    response = _request_json(Request(url, headers={"Authorization": "Bearer " + credential}))
    token = response.get("value")
    if not isinstance(token, str) or not token or len(token) > 8192:
        raise ValueError("invalid GitHub Actions OIDC response")
    return token


class RemoteRegistryWriter:
    """Keep the CLI GitHub read path while forwarding each complete record once."""

    def __init__(self, url):
        endpoint = urlsplit(url)
        if (endpoint.scheme != "https" or not endpoint.hostname or endpoint.username
                or endpoint.password or endpoint.port not in (None, 443)
                or endpoint.path != WRITE_PATH or endpoint.query or endpoint.fragment):
            raise ValueError("configure the HTTPS Android registry writer endpoint")
        self.url = url
        self.pending_ref = None

    def write(self, route, body):
        if route == "git/tags":
            self.pending_ref = None
            tag = body["tag"]
            if not tag.startswith("android-release-code/"):
                raise ValueError("unexpected registry tag prefix")
            payload = encode_record(tag.removeprefix("android-release-code/"), body["object"],
                                    json.loads(body["message"]))
            token = _oidc_token(audience(payload))
            result = _request_json(Request(
                self.url, data=payload, method="POST",
                headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
            ))
            tag_result, ref_result = result.get("tag"), result.get("ref")
            if (not isinstance(tag_result, dict) or tag_result.get("tag") != tag
                    or not isinstance(ref_result, dict) or ref_result.get("ref") != "refs/tags/" + tag
                    or not isinstance(ref_result.get("object"), dict)
                    or ref_result["object"].get("sha") != tag_result.get("sha")):
                raise ValueError("registry writer returned a mismatched tag pair")
            self.pending_ref = ({"ref": ref_result["ref"], "sha": tag_result.get("sha")}, ref_result)
            return tag_result
        pending, self.pending_ref = self.pending_ref, None
        if route == "git/refs" and pending is not None and body == pending[0]:
            return pending[1]
        raise ValueError("registry write is outside the authorized tag pair")
