"""Offline BUILD/REUSE decision for the existing Android PR job."""

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Literal

from .worker_build_fingerprint import AndroidBuildInputs, fingerprint_android_pr
from .worker_build_provenance import (
    BUILD, BuildIdentity, GitHubBuildProof, read_verified_proof, valid_identity,
)


def decide_android_build(
    current: BuildIdentity, prior: BuildIdentity, inputs: AndroidBuildInputs | None,
    read: Callable[[BuildIdentity], GitHubBuildProof | None], *,
    event: str, eligible_pr: bool, now: datetime, max_age: timedelta,
) -> Literal["BUILD", "REUSE"]:
    """Caller supplies trusted event, PR eligibility, job identities and measurements."""
    if (
        event != "pull_request" or eligible_pr is not True
        or not valid_identity(current) or not valid_identity(prior)
        or current.repository != prior.repository or current.pull_request != prior.pull_request
        or (current.run_id == prior.run_id and prior.attempt >= current.attempt)
    ):
        return BUILD
    fingerprint = fingerprint_android_pr(current, inputs)
    if fingerprint == BUILD:
        return BUILD
    proof = read_verified_proof(
        prior, read, workflow_path=".github/workflows/worker-multiplatform.yml",
        job_name="android / apk", now=now, max_age=max_age,
        expected_fingerprint=fingerprint,
    )
    return "REUSE" if proof == prior else BUILD
