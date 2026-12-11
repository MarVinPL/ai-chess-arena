from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from io import BytesIO
import unittest
from zipfile import ZIP_DEFLATED, ZipFile

from scripts.worker_build_provenance import (
    BUILD,
    BuildIdentity,
    GitHubBuildProof,
    MAX_PROOF_BYTES,
    PROOF_FILE,
    encode_proof,
    read_verified_proof,
)


NOW = datetime(2026, 12, 11, tzinfo=timezone.utc)
IDENTITY = BuildIdentity("MarVinPL/ai-chess-arena", 12, 34, 2, 56, "a" * 40)
WORKFLOW = ".github/workflows/worker-multiplatform.yml"
JOB = "android / apk"
TTL = timedelta(hours=12)


def archive_for(payload, *, name=PROOF_FILE):
    stream = BytesIO()
    with ZipFile(stream, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr(name, payload)
    return stream.getvalue()


def snapshot(archive):
    return GitHubBuildProof(
        IDENTITY, "pull_request", WORKFLOW, JOB, "success",
        NOW - timedelta(minutes=1), False, f"sha256:{sha256(archive).hexdigest()}",
        archive,
    )


class WorkerBuildProvenanceTests(unittest.TestCase):
    def verify(self, reader):
        return read_verified_proof(
            IDENTITY, reader, workflow_path=WORKFLOW, job_name=JOB,
            now=NOW, max_age=TTL,
        )

    def test_exact_verified_proof(self):
        proof = snapshot(archive_for(encode_proof(IDENTITY)))
        self.assertEqual(self.verify(lambda identity: proof if identity == IDENTITY else None), IDENTITY)

    def test_unknown_or_wrong_source_requires_build(self):
        proof = snapshot(archive_for(encode_proof(IDENTITY)))
        changes = (
            {"identity": replace(IDENTITY, repository="other/arena")},
            {"identity": replace(IDENTITY, pull_request=123)},
            {"identity": replace(IDENTITY, run_id=35)},
            {"identity": replace(IDENTITY, attempt=1)},
            {"identity": replace(IDENTITY, job_id=55)},
            {"identity": replace(IDENTITY, checkout_sha="b" * 40)},
            {"event": "push"}, {"workflow_path": "different"}, {"job_name": "wrong"},
            {"conclusion": "skipped"}, {"artifact_expired": True},
            {"artifact_digest": ""}, {"completed_at": NOW - TTL},
            {"completed_at": NOW + timedelta(seconds=1)},
            {"completed_at": NOW.replace(tzinfo=None)},
            {"identity": replace(IDENTITY, attempt=2.0)},
        )
        for change in changes:
            with self.subTest(change=change):
                self.assertEqual(self.verify(lambda _: replace(proof, **change)), BUILD)

    def test_missing_or_unavailable_metadata_requires_build(self):
        self.assertEqual(self.verify(lambda _: None), BUILD)

        def unavailable(_):
            raise TimeoutError("GitHub read timed out")

        self.assertEqual(self.verify(unavailable), BUILD)

    def test_tampered_archive_and_incomplete_proof_require_build(self):
        valid = snapshot(archive_for(encode_proof(IDENTITY)))
        for archive in (
            b"not a zip",
            archive_for(b"{}"),
            archive_for(encode_proof(IDENTITY).replace(b'"version":1', b'"version":1,"version":1')),
            archive_for(encode_proof(replace(IDENTITY, attempt=1))),
            archive_for(encode_proof(IDENTITY), name="../" + PROOF_FILE),
            archive_for(b"z" * (MAX_PROOF_BYTES + 1)),
        ):
            with self.subTest(archive=archive[:40]):
                self.assertEqual(self.verify(lambda _: snapshot(archive)), BUILD)
                self.assertEqual(self.verify(lambda _: replace(valid, archive=archive)), BUILD)

    def test_incomplete_adapter_response_requires_build(self):
        def incomplete(_):
            return {}["required_metadata"]

        self.assertEqual(self.verify(incomplete), BUILD)

    def test_invalid_expected_identity_does_not_read_proof(self):
        def read(_):
            self.fail("Invalid identity must not query the reader")

        self.assertEqual(read_verified_proof(
            replace(IDENTITY, attempt=True), read, workflow_path=WORKFLOW,
            job_name=JOB, now=NOW, max_age=TTL,
        ), BUILD)
