"""#584 stage 1: offline comparison of a bounded, redacted systemd snapshot.

This is NOT a systemd unit parser, privileged observer or deployment API.
Matching the observed legacy baseline never authorizes activation.
Do not pass raw systemctl show output, environment or credential values.
"""
from __future__ import annotations

from dataclasses import dataclass
import re

MAX_BYTES = 16 * 1024
LEGACY_CODE = "/home/debian/ai-chess-arena-live-755cfbd"
DATA = "/var/lib/ai-chess-arena"
FRAGMENT = "/etc/systemd/system/ai-chess-arena.service"
DROPINS = tuple(FRAGMENT + ".d/" + x for x in
                ("90-consolidated.conf", "95-release-755cfbd.conf"))

# Exact observed, redacted systemd 257 property vocabulary. This is a
# historical compatibility baseline, not a desired future security policy.
SCALARS = {
    "Type": "simple", "User": "debian", "Group": "debian",
    "WorkingDirectory": LEGACY_CODE, "FragmentPath": FRAGMENT,
    "ProtectSystem": "full", "ProtectHome": "read-only",
    "NoNewPrivileges": "yes", "PrivateTmp": "yes", "PrivateDevices": "yes",
    "ProtectKernelTunables": "yes", "ProtectKernelModules": "yes",
    "ProtectKernelLogs": "yes", "ProtectControlGroups": "yes",
    "ProtectClock": "yes", "ProtectHostname": "yes",
    "RestrictSUIDSGID": "yes", "LockPersonality": "yes",
    "RestrictRealtime": "yes", "SystemCallArchitectures": "native",
    "KillMode": "control-group", "KillSignal": "15",
    "TimeoutStopUSec": "30s", "TimeoutStartUSec": "1min 30s",
    "Restart": "on-failure", "RestartUSec": "5s", "UMask": "0077",
    "StandardOutput": "journal", "StandardError": "journal",
    "RuntimeDirectory": "", "RuntimeDirectoryMode": "0755",
    "ActiveState": "active", "UnitFileState": "enabled",
    "NeedDaemonReload": "no",
    "EnvironmentFiles": "/etc/ai-chess-arena/auth.env (ignore_errors=no)",
}
SETS = {
    "ReadWritePaths": (DATA, DATA + "/managed-models"),
    "ReadOnlyPaths": ("/home/debian/ai-agent/bin/llamafile",),
    "InaccessiblePaths": ("/home/debian/ai-agent/models",),
    "BindPaths": (), "BindReadOnlyPaths": (), "AmbientCapabilities": (),
    "RequiresMountsFor": (LEGACY_CODE,),
    "RestrictAddressFamilies": ("AF_INET", "AF_INET6", "AF_UNIX"),
}
ORDERED = {"DropInPaths": DROPINS}
KEYS = frozenset(SCALARS) | frozenset(SETS) | frozenset(ORDERED) | {"MainPID"}


class InvalidSnapshot(ValueError):
    """Malformed or unsupported input; never include input values in errors."""


@dataclass(frozen=True)
class Comparison:
    matches_observed_legacy: bool
    mismatched_properties: tuple[str, ...]
    deployment_authorized: bool = False
    execution_authorized: bool = False


def compare_snapshot(raw: bytes) -> Comparison:
    """Compare exact safe property names, without returning supplied values.

    The caller must acquire the allowlisted properties independently.
    A matching snapshot is neither authenticated nor a complete security
    assessment. Missing, duplicate, unknown or malformed fields refuse.
    """
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_BYTES:
        raise InvalidSnapshot("invalid snapshot size or type")
    if any(c not in range(32, 127) and c != 10 for c in raw):
        raise InvalidSnapshot("unsupported snapshot encoding")
    if not raw.endswith(b"\n"):
        raise InvalidSnapshot("incomplete snapshot")
    seen = {}
    for line in raw.decode("ascii").splitlines():
        key, sep, value = line.partition("=")
        if not sep or key not in KEYS or key in seen:
            raise InvalidSnapshot("unknown, duplicate or malformed property")
        seen[key] = value
    if seen.keys() != KEYS:
        raise InvalidSnapshot("missing required property")
    drift = [key for key, value in SCALARS.items() if seen[key] != value]
    for key, values in SETS.items():
        # No shell expansion, escaping, prefixes or path normalization.
        items = seen[key].split(" ") if seen[key] else []
        if len(items) != len(set(items)) or set(items) != set(values):
            drift.append(key)
    for key, values in ORDERED.items():
        if seen[key] != " ".join(values):
            drift.append(key)
    # PID is deliberately not pinned to the historical observation.
    if not re.fullmatch(r"[1-9][0-9]{0,9}", seen["MainPID"]) or int(seen["MainPID"]) > 2**31-1:
        drift.append("MainPID")
    return Comparison(not drift, tuple(sorted(drift)))
