"""WSGI endpoint for the isolated Android release registry writer."""

import json
import logging
import os
from pathlib import Path
import re
import stat
import subprocess
from threading import Lock

import jwt
from jwt import PyJWKClient

from android_release_registry import (
    NUMBER, REGISTRY_APP_ID, SHA256, SIGN_INTENT_KEY, RegistryError, create_record,
    reservation_identity, strict_json,
    verify_registry_rulesets,
)
from android_release_registry_app import (
    OPERATION_KEY, REPOSITORY, REPOSITORY_ID, SHA, TAG, TAG_PREFIX,
    RegistryAppWriter, RegistryGitHubHTTPError,
)
from android_release_registry_remote import MAX_BODY_BYTES, WRITE_PATH, audience


ISSUER = "https://token.actions.githubusercontent.com"
TRUSTED_WORKFLOW = f"{REPOSITORY}/.github/workflows/worker-android-trusted-release.yml@refs/heads/main"
LOGGER = logging.getLogger(__name__)


def verify_identity(token, body, workflow_sha, jwks):
    if len(token) > 8192 or not re.fullmatch(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+){2}", token):
        raise ValueError("malformed OIDC token")
    key = jwks.get_signing_key_from_jwt(token)
    claims = jwt.decode(token, key.key, algorithms=["RS256"], audience=audience(body), issuer=ISSUER,
                        options={"require": ["exp", "iat", "nbf"], "strict_aud": True})
    expected = {
        "repository": REPOSITORY,
        "repository_id": str(REPOSITORY_ID),
        "repository_owner_id": "5693770",
        "ref": "refs/heads/main",
        "event_name": "workflow_dispatch",
        "workflow_ref": TRUSTED_WORKFLOW,
        "workflow_sha": workflow_sha,
        "sha": workflow_sha,
        "runner_environment": "github-hosted",
    }
    if any(claims.get(name) != value for name, value in expected.items()):
        raise ValueError("OIDC token does not describe the approved workflow")
    return claims


def parse_record(body):
    payload = strict_json(body.decode("utf-8"))
    if not isinstance(payload, dict) or set(payload) != {"key", "target", "record"}:
        raise ValueError("invalid registry record envelope")
    key, target, record = (payload[field] for field in ("key", "target", "record"))
    if (not isinstance(key, str) or key == "baseline" or re.fullmatch(NUMBER, key)
            or not TAG.fullmatch(TAG_PREFIX + key)
            or not isinstance(target, str) or not SHA.fullmatch(target)
            or not isinstance(record, dict) or type(record.get("schema")) is not int
            or record["schema"] not in (1, 2) or type(record.get("version_code")) is not int
            or "-reusable-" in key):
        raise ValueError("invalid registry record")
    if key.startswith("allocation-"):
        revision = int(key.removeprefix("allocation-"))
        identity = reservation_identity(record)
        if (record != {"schema": 2, "version_code": record["version_code"], "revision": revision, **identity}
                or type(record["revision"]) is not int or target != identity["source_sha"]
                or not re.fullmatch(NUMBER, str(record["version_code"]))):
            raise ValueError("invalid allocation record")
        return key, target, record
    if key.rsplit("-", 1)[-1] != str(record["version_code"]):
        raise ValueError("invalid registry record code")
    operation = re.fullmatch(OPERATION_KEY, key)
    if "recovery" in record:
        recovery = record["recovery"]
        if (operation is None or not operation[2].startswith("publish-") or record["schema"] != 2
                or not isinstance(recovery, dict) or recovery.keys() != {"source_sha", "workflow_sha", "tag_sha"}
                or not all(isinstance(value, str) and SHA.fullmatch(value) for value in recovery.values())
                or recovery["workflow_sha"] != target or "recovery_workflow_sha" in record):
            raise ValueError("invalid anchored recovery claim")
    if "recovery_workflow_sha" in record:
        if (operation is None or not operation[2].startswith("published-") or record["schema"] != 2
                or record["recovery_workflow_sha"] != target):
            raise ValueError("invalid anchored recovery receipt")
    intent = re.fullmatch(SIGN_INTENT_KEY, operation[2] if operation else key)
    if intent and (record.keys() != {"schema", "version_code", "run_id", "operation_id", "fingerprint"}
                   or record["schema"] != 2 or record["run_id"] != intent[1]
                   or (operation and record["operation_id"] != operation[1])
                   or not all(isinstance(record[k], str) and re.fullmatch(SHA256, record[k])
                              for k in ("operation_id", "fingerprint"))):
        raise ValueError("invalid signing intent")
    return key, target, record


def service_credential(name):
    path = Path(os.environ["CREDENTIALS_DIRECTORY"]) / name
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or stat.S_IMODE(info.st_mode) not in (0o400, 0o440):
        raise ValueError("unsafe systemd registry credential")
    return path


def ruleset_reader(path):
    token = path.read_text(encoding="ascii").strip()
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,1024}", token):
        raise ValueError("invalid ruleset audit credential")

    def read(route):
        if not re.fullmatch(r"rulesets/" + NUMBER, route):
            raise RegistryError("unexpected ruleset audit route")
        try:
            result = subprocess.run(
                ["/usr/bin/gh", "api", "--method", "GET", f"repos/{REPOSITORY}/{route}"],
                env={"GH_TOKEN": token, "GH_PROMPT_DISABLED": "1", "HOME": "/nonexistent",
                     "PATH": "/usr/bin:/bin"},
                capture_output=True, text=True, timeout=8, check=True,
            )
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            raise RegistryError("GitHub ruleset audit failed") from None
        payload = strict_json(result.stdout)
        if not isinstance(payload, dict):
            raise RegistryError("invalid ruleset audit response")
        return payload

    return read


def create_app():
    workflow_sha = os.environ["ANDROID_RELEASE_WRITER_WORKFLOW_SHA"]
    immutable_id = os.environ["ANDROID_RELEASE_RULESET_ID"]
    creation_id = os.environ["ANDROID_RELEASE_CREATION_RULESET_ID"]
    if not SHA.fullmatch(workflow_sha):
        raise ValueError("configure the reviewed trusted release workflow SHA")
    if immutable_id == creation_id or not all(re.fullmatch(NUMBER, value) for value in (immutable_id, creation_id)):
        raise ValueError("configure both registry ruleset IDs")
    key_path = service_credential("github-app.pem")
    reader = ruleset_reader(service_credential("ruleset-audit-token"))
    jwks = PyJWKClient(ISSUER + "/.well-known/jwks", timeout=5)
    lock = Lock()

    def response(start_response, status, value):
        data = json.dumps(value, separators=(",", ":")).encode("utf-8")
        start_response(status, [("Content-Type", "application/json"),
                                ("Content-Length", str(len(data))), ("Cache-Control", "no-store")])
        return [data]

    def application(environ, start_response):
        if environ["PATH_INFO"] != WRITE_PATH or environ.get("QUERY_STRING"):
            return response(start_response, "404 Not Found", {})
        if environ["REQUEST_METHOD"] != "POST":
            return response(start_response, "405 Method Not Allowed", {})
        length = environ.get("CONTENT_LENGTH", "")
        if (environ.get("CONTENT_TYPE") != "application/json"
                or not re.fullmatch(r"[1-9][0-9]{0,4}", length) or int(length) > MAX_BODY_BYTES):
            return response(start_response, "400 Bad Request", {})
        authorization = environ.get("HTTP_AUTHORIZATION", "")
        if not authorization.startswith("Bearer "):
            return response(start_response, "401 Unauthorized", {})
        body = environ["wsgi.input"].read(int(length))
        if len(body) != int(length):
            return response(start_response, "400 Bad Request", {})
        try:
            claims = verify_identity(authorization.removeprefix("Bearer "), body, workflow_sha, jwks)
        except (jwt.PyJWTError, ValueError, OSError):
            return response(start_response, "401 Unauthorized", {})
        try:
            key, target, record = parse_record(body)
        except (RegistryError, ValueError, KeyError, TypeError, RecursionError):
            return response(start_response, "400 Bad Request", {})
        if ((key.startswith("allocation-") and record["workflow_sha"] != claims["workflow_sha"])
                or (("recovery" in record or "recovery_workflow_sha" in record)
                    and target != claims["workflow_sha"])):
            return response(start_response, "401 Unauthorized", {})
        operation = re.fullmatch(OPERATION_KEY, key)
        if re.fullmatch(SIGN_INTENT_KEY, operation[2] if operation else key) and claims.get("run_id") != record["run_id"]:
            return response(start_response, "401 Unauthorized", {})
        with lock:
            stage = "verify-rulesets"
            try:
                verify_registry_rulesets(reader, immutable_id, creation_id)
                writer = RegistryAppWriter(REGISTRY_APP_ID, key_path=key_path)
                stage = "create-record"
                tag, ref = create_record(writer.write, key, target, record)
            except RegistryGitHubHTTPError as error:
                LOGGER.warning("Android registry %s failed: GitHub HTTP %d", error.stage, error.status)
                return response(start_response, "502 Bad Gateway", {})
            except (RegistryError, ValueError, KeyError, TypeError, OSError) as error:
                LOGGER.warning("Android registry %s failed: %s", stage, type(error).__name__)
                return response(start_response, "502 Bad Gateway", {})
        return response(start_response, "201 Created", {
            "tag": {"tag": tag["tag"], "sha": tag["sha"]},
            "ref": {"ref": ref["ref"], "object": {"sha": ref["object"]["sha"]}},
        })

    return application
