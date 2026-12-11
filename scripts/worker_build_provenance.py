"""Read and validate a previous Android PR build proof without activating reuse."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from io import BytesIO
import json
import re
from typing import Literal
from zipfile import BadZipFile, ZipFile
from zlib import error as DecompressionError


PROOF_FILE = "worker-build-proof.json"
MAX_PROOF_BYTES = 16 * 1024
BUILD = "BUILD"


@dataclass(frozen=True)
class BuildIdentity:
    repository: str
    pull_request: int
    run_id: int
    attempt: int
    job_id: int
    checkout_sha: str


@dataclass(frozen=True)
class GitHubBuildProof:
    """Snapshot from the trusted reader, independent of the archive contents.

    The reader must obtain run and job metadata for the exact attempt and bind
    the artifact to that run. It must not infer the attempt from a branch name
    or from the artifact payload. An unverifiable association is unavailable.
    """

    identity: BuildIdentity
    event: str
    workflow_path: str
    job_name: str
    conclusion: str
    completed_at: datetime
    artifact_expired: bool
    artifact_digest: str
    archive: bytes


def valid_identity(identity: BuildIdentity) -> bool:
    return (
        isinstance(identity, BuildIdentity)
        and isinstance(identity.repository, str)
        and bool(re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", identity.repository))
        and all(type(value) is int and value > 0 for value in (
            identity.pull_request, identity.run_id, identity.attempt, identity.job_id
        ))
        and isinstance(identity.checkout_sha, str)
        and bool(re.fullmatch(r"[a-f0-9]{40}", identity.checkout_sha))
    )


def read_verified_proof(
    expected: BuildIdentity,
    read: Callable[[BuildIdentity], GitHubBuildProof | None],
    *,
    workflow_path: str,
    job_name: str,
    now: datetime,
    max_age: timedelta,
    expected_fingerprint: str | None = None,
) -> BuildIdentity | Literal["BUILD"]:
    """Return verified provenance or the fail-closed BUILD result.

    Expected identity and job policy come from the caller, never the artifact.
    A verified proof alone does not establish equality of build inputs.
    """
    if (
        not valid_identity(expected)
        or not isinstance(workflow_path, str) or not workflow_path
        or not isinstance(job_name, str) or not job_name
        or not isinstance(now, datetime) or now.utcoffset() is None
        or not isinstance(max_age, timedelta) or max_age <= timedelta(0)
    ):
        return BUILD

    try:
        proof = read(expected)
        if (
            not isinstance(proof, GitHubBuildProof)
            or not valid_identity(proof.identity)
            or proof.identity != expected
            or proof.event != "pull_request"
            or proof.workflow_path != workflow_path
            or proof.job_name != job_name
            or proof.conclusion != "success"
            or proof.artifact_expired is not False
            or not isinstance(proof.completed_at, datetime)
            or proof.completed_at.utcoffset() is None
            or not timedelta(0) <= (
                now.astimezone(timezone.utc) - proof.completed_at.astimezone(timezone.utc)
            ) < max_age
            or not isinstance(proof.archive, bytes)
            or not 0 < len(proof.archive) <= MAX_PROOF_BYTES
            or proof.artifact_digest != f"sha256:{sha256(proof.archive).hexdigest()}"
        ):
            return BUILD

        with ZipFile(BytesIO(proof.archive)) as archive:
            members = archive.infolist()
            if (
                len(members) != 1
                or members[0].filename != PROOF_FILE
                or not 0 < members[0].file_size <= MAX_PROOF_BYTES
            ):
                return BUILD
            payload = archive.read(members[0])
    except (OSError, ValueError, TypeError, KeyError, BadZipFile, RuntimeError, EOFError, DecompressionError):
        return BUILD

    # Compare canonical bytes to reject duplicate keys, alternate types and
    # ambiguous payloads before any future consumer can interpret them.
    try:
        canonical = encode_proof(expected, expected_fingerprint)
    except ValueError:
        return BUILD
    return expected if payload == canonical else BUILD


def encode_proof(identity: BuildIdentity, fingerprint: str | None = None) -> bytes:
    """Canonical JSON contract for the small proof produced by the build job."""
    fields = {"version": 1, **asdict(identity)}
    if fingerprint is not None:
        if not isinstance(fingerprint, str) or not re.fullmatch(r"android-pr-v1:[0-9a-f]{64}", fingerprint):
            raise ValueError("Invalid Android PR fingerprint")
        fields.update(version=2, fingerprint=fingerprint)
    return json.dumps(fields, sort_keys=True, separators=(",", ":")).encode("ascii")
