"""Versioned, non-secret configuration handed to the transient build service."""
from dataclasses import asdict, dataclass
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import re

from build_preflight import BackupClearance, Profile, WRITE_ROOTS

ATTEMPT = re.compile(r"[0-9a-f]{32}")
SHA = re.compile(r"[0-9a-f]{40}")
CREDENTIAL = "arena-build.json"
STATE_DIRECTORY = Path("/var/lib/arena-android-build")
PUBLICATION_ROOT = Path("/run/arena-build-admission")
# These paths are also used in systemd properties with list/specifier syntax.
SAFE_PATH = re.compile(r"/[A-Za-z0-9_./+-]+")


def checked_path(value):
    if not isinstance(value, str) or not SAFE_PATH.fullmatch(value):
        raise ValueError("invalid build path")
    path = Path(value)
    if str(path) != value or path.resolve(strict=True) != path or not path.is_dir():
        raise ValueError("noncanonical build directory")
    return path


@dataclass(frozen=True)
class Handoff:
    profile: Profile
    paths: dict
    budgets: dict
    backup: BackupClearance
    java_home: str

    def encode(self, attempt, sha):
        if not ATTEMPT.fullmatch(attempt) or not SHA.fullmatch(sha):
            raise ValueError("invalid build identity")
        if set(self.paths) != WRITE_ROOTS or set(self.budgets) != WRITE_ROOTS:
            raise ValueError("incomplete build roots or budgets")
        if any(type(n) is not int or n <= 0 for n in self.budgets.values()):
            raise ValueError("invalid disk budget")
        roots = [checked_path(value) for value in self.paths.values()]
        forbidden = (Path("/etc"), Path("/usr"), Path("/var"), Path("/home"),
                     Path("/home/debian"), Path("/run"))
        if any(root in forbidden or root.is_relative_to(STATE_DIRECTORY)
               or STATE_DIRECTORY.is_relative_to(root)
               or root.is_relative_to(PUBLICATION_ROOT)
               or PUBLICATION_ROOT.is_relative_to(root) for root in roots):
            raise ValueError("overbroad build write root")
        checked_path(self.java_home)
        if (self.backup.confirmed is not True
                or self.backup.checked_at.utcoffset() is None
                or self.backup.clear_until.utcoffset() is None):
            raise ValueError("missing confirmed backup window")
        return json.dumps(dict(version=1, attempt=attempt, sha=sha,
                               profile=asdict(self.profile), paths=self.paths,
                               budgets=self.budgets, java_home=self.java_home,
                               checked_at=self.backup.checked_at.isoformat(),
                               clear_until=self.backup.clear_until.isoformat()),
                          sort_keys=True, separators=(",", ":")).encode()

    @classmethod
    def decode(cls, raw, attempt, sha, digest):
        if len(raw) > 16384 or sha256(raw).hexdigest() != digest:
            raise ValueError("invalid build handoff digest")
        data = json.loads(raw)
        config = cls(Profile(**data["profile"]), data["paths"], data["budgets"],
                     BackupClearance(datetime.fromisoformat(data["checked_at"]),
                                     datetime.fromisoformat(data["clear_until"]), True),
                     data["java_home"])
        if config.encode(attempt, sha) != raw:
            raise ValueError("invalid build handoff identity or schema")
        return config
