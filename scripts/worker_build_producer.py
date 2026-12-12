"""Produce a v2 PR manifest from completed APK verification and measured inputs."""

import re

from .worker_build_fingerprint import AndroidBuildInputs, fingerprint_android_pr
from .worker_build_provenance import BUILD, BuildIdentity, encode_proof, valid_identity


def proof_after_verification(
    identity: BuildIdentity, inputs: AndroidBuildInputs | None, *,
    event: str, verified: bool, badging: str,
) -> bytes | None:
    """The build job supplies aapt dump badging for the APK it just verified."""
    if (
        event != "pull_request" or verified is not True or not valid_identity(identity)
        or not isinstance(inputs, AndroidBuildInputs) or not isinstance(badging, str)
    ):
        return None
    packages = [line for line in badging.splitlines() if line.startswith("package:")]
    native = [line for line in badging.splitlines() if line.startswith("native-code:")]
    if len(packages) != 1 or native != [f"native-code: '{inputs.abi}'"]:
        return None
    for key, expected in (("name", inputs.package_id), ("versionCode", str(inputs.version_code)),
                          ("versionName", inputs.version_name)):
        values = re.findall(r"(?:^|\s)" + key + r"='([^']*)'(?=\s|$)", packages[0])
        if values != [expected]:
            return None
    fingerprint = fingerprint_android_pr(identity, inputs)
    return None if fingerprint == BUILD else encode_proof(identity, fingerprint)
