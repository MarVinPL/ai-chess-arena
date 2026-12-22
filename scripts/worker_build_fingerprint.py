"""Fingerprint independently measured inputs of an Android PR compilation."""

from dataclasses import dataclass
from hashlib import sha256
import json
import re
from typing import Literal

from .worker_build_provenance import BUILD, BuildIdentity


# The source tree includes tracked sources, lockfiles, scripts, icons, workflows
# and gitlinks. Separate digests cover effective inputs outside that tree.
MATERIALS = frozenset({
    "action_sources", "build_environment", "generated_project", "gitlink_contents",
    "gradle_cache_key", "manifest", "resolved_dependencies",
})
TOOLCHAINS = frozenset({
    "android_build_tools", "android_cmdline_tools", "android_platform",
    "android_platform_tools", "cargo", "gradle", "jdk", "ndk", "node", "npm",
    "rustc", "tauri_cli",
})


@dataclass(frozen=True)
class AndroidBuildInputs:
    """Measurements supplied by the trusted caller for the exact checkout.

    Digests are lowercase SHA-256 of content or canonical inventories, except
    for the Git tree object ID. Each toolchain digest covers its actual
    revision and bytes. Leave an input unknown if it cannot be independently
    measured or if the build can select different bytes after measurement.
    """

    checkout_sha: str
    source_tree: str
    package_id: str
    version_code: int
    version_name: str
    abi: str
    mode: str
    materials: dict[str, str]
    toolchains: dict[str, str]


def _hex_digest(value: str, length: int) -> bool:
    return (
        isinstance(value, str)
        and bool(re.fullmatch(rf"[0-9a-f]{{{length}}}", value))
        and value != "0" * length
    )


def _complete_digests(values: dict[str, str], expected: frozenset[str]) -> bool:
    return (
        isinstance(values, dict)
        and values.keys() == expected
        and all(_hex_digest(value, 64) for value in values.values())
    )


def fingerprint_android_pr(
    provenance: BuildIdentity | Literal["BUILD"],
    inputs: AndroidBuildInputs | None,
) -> str:
    """Return a versioned fingerprint or BUILD for unavailable evidence.

    Provenance binds the snapshot to its checkout. The checkout commit ID is
    omitted from the digest, so different commits with identical trees and
    effective inputs compare equal. Equality alone does not authorize reuse.
    """
    if (
        not isinstance(provenance, BuildIdentity)
        or not isinstance(inputs, AndroidBuildInputs)
        or not _hex_digest(inputs.checkout_sha, 40)
        or inputs.checkout_sha != provenance.checkout_sha
        or not _hex_digest(inputs.source_tree, 40)
        or not isinstance(inputs.package_id, str)
        or not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]*(\.[a-zA-Z][a-zA-Z0-9_]*)+", inputs.package_id)
        or type(inputs.version_code) is not int
        or not 1 <= inputs.version_code <= 999_999_999
        or not isinstance(inputs.version_name, str)
        or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", inputs.version_name)
        or inputs.abi != "arm64-v8a"
        or inputs.mode != "release"
        or not _complete_digests(inputs.materials, MATERIALS)
        or not _complete_digests(inputs.toolchains, TOOLCHAINS)
    ):
        return BUILD

    payload = {
        "abi": inputs.abi,
        "materials": inputs.materials,
        "mode": inputs.mode,
        "package_id": inputs.package_id,
        "source_tree": inputs.source_tree,
        "toolchains": inputs.toolchains,
        "version_code": inputs.version_code,
        "version_name": inputs.version_name,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("ascii")
    return "android-pr-v1:" + sha256(encoded).hexdigest()
