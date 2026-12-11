from dataclasses import replace
import unittest

from scripts.worker_build_fingerprint import fingerprint_android_pr
from scripts.worker_build_provenance import BUILD, encode_proof
from scripts.worker_build_reuse import decide_android_build
from test_worker_build_fingerprint import inputs
from test_worker_build_provenance import IDENTITY, NOW, TTL, archive_for, snapshot


class AndroidDecisionTests(unittest.TestCase):
    def setUp(self):
        self.current = replace(IDENTITY, run_id=99, checkout_sha="c" * 40)
        self.inputs = replace(inputs(), checkout_sha=self.current.checkout_sha)
        fingerprint = fingerprint_android_pr(IDENTITY, inputs())
        self.proof = snapshot(archive_for(encode_proof(IDENTITY, fingerprint)))

    def decide(self, **changes):
        args = dict(current=self.current, prior=IDENTITY, inputs=self.inputs,
                    read=lambda _: self.proof, event="pull_request", eligible_pr=True,
                    now=NOW, max_age=TTL)
        return decide_android_build(**(args | changes))

    def test_only_eligible_pr_with_matching_proof_reuses(self):
        self.assertEqual(self.decide(), "REUSE")
        for change in (dict(event="push"), dict(eligible_pr=False),
                       dict(current=IDENTITY), dict(prior=replace(IDENTITY, pull_request=88)),
                       dict(inputs=None), dict(read=lambda _: None)):
            with self.subTest(change=change):
                self.assertEqual(self.decide(**change), BUILD)

    def test_gitlink_or_toolchain_changes_require_build(self):
        for field, key in (("materials", "gitlink_contents"), ("toolchains", "ndk")):
            changed = {**getattr(self.inputs, field), key: "9" * 64}
            self.assertEqual(self.decide(inputs=replace(self.inputs, **{field: changed})), BUILD)

    def test_old_manifest_failed_job_and_api_failure_require_build(self):
        old = snapshot(archive_for(encode_proof(IDENTITY)))
        self.assertEqual(self.decide(read=lambda _: old), BUILD)
        self.assertEqual(self.decide(read=lambda _: replace(self.proof, conclusion="failure")), BUILD)

        def unavailable(_):
            raise TimeoutError()

        self.assertEqual(self.decide(read=unavailable), BUILD)

    def test_producer_binds_verified_package_to_reusable_proof(self):
        from scripts.worker_build_producer import proof_after_verification

        badging = ("package: name='pl.arena.worker' versionCode='1005' versionName='1.2.3'\n"
                   "native-code: 'arm64-v8a'")
        args = dict(event="pull_request", verified=True, badging=badging)
        payload = proof_after_verification(IDENTITY, inputs(), **args)
        self.assertIsInstance(payload, bytes)
        self.assertEqual(self.decide(read=lambda _: snapshot(archive_for(payload))), "REUSE")
        for change in (dict(verified=False), dict(event="push"),
                       dict(badging=badging.replace("1005", "1006")),
                       dict(badging=badging.replace("arm64-v8a", "x86")),
                       dict(badging=badging + "\n" + badging)):
            with self.subTest(change=change):
                self.assertIsNone(proof_after_verification(IDENTITY, inputs(), **(args | change)))
