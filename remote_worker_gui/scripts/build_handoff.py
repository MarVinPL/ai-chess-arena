"""Versioned, non-secret configuration handed to the transient build service."""
from dataclasses import asdict, dataclass
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import re

from build_preflight import BackupClearance, Profile, WRITE_ROOTS
import build_storage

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
    storage: dict | None = None

    def check_storage(self, *, host=True):
        try:
            return build_storage.verify(self.paths, self.storage, host=host)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            raise build_storage.StorageIdentityError(str(exc)) from exc

    def require_bound_storage(self):
        try:
            return build_storage.require_bound(self.storage)
        except (ValueError, TypeError, KeyError) as exc:
            raise build_storage.StorageIdentityError(str(exc)) from exc

    def encode(self, attempt, sha, *, host=True):
        if not ATTEMPT.fullmatch(attempt) or not SHA.fullmatch(sha):
            raise ValueError("invalid build identity")
        if set(self.paths) != WRITE_ROOTS or set(self.budgets) != WRITE_ROOTS:
            raise ValueError("incomplete build roots or budgets")
        if any(type(n) is not int or n <= 0 for n in self.budgets.values()):
            raise ValueError("invalid disk budget")
        # Storage refusal must be distinguishable from ordinary malformed
        # handoff errors even when the unmounted directory no longer exists.
        self.check_storage(host=host)
        roots = [checked_path(value) for value in self.paths.values()]
        forbidden = (Path("/etc"), Path("/usr"), Path("/var"), Path("/home"),
                     Path("/home/debian"), Path("/run"))
        if any(root in forbidden or root.is_relative_to(STATE_DIRECTORY)
               or STATE_DIRECTORY.is_relative_to(root)
               or root.is_relative_to(PUBLICATION_ROOT)
               or PUBLICATION_ROOT.is_relative_to(root) for root in roots):
            raise ValueError("overbroad build write root")
        if any(root in (Path("/"), Path("/data"), Path("/data/development")) for root in roots):
            raise ValueError("overbroad build write root")
        if self.storage is not None and any(a == b or a.is_relative_to(b) or b.is_relative_to(a)
                for i, a in enumerate(roots) for b in roots[i+1:]):
            raise ValueError("overlapping storage write roots")
        checked_path(self.java_home)
        if (self.backup.confirmed is not True
                or self.backup.checked_at.utcoffset() is None
                or self.backup.clear_until.utcoffset() is None):
            raise ValueError("missing confirmed backup window")
        payload = dict(version=2 if self.storage is not None else 1, attempt=attempt, sha=sha,
                               profile=asdict(self.profile), paths=self.paths,
                               budgets=self.budgets, java_home=self.java_home,
                               checked_at=self.backup.checked_at.isoformat(),
                               clear_until=self.backup.clear_until.isoformat())
        if self.storage is not None:
            payload["storage"] = self.storage
        return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()

    @classmethod
    def decode(cls, raw, attempt, sha, digest, *, host=True):
        if len(raw) > 16384 or sha256(raw).hexdigest() != digest:
            raise ValueError("invalid build handoff digest")
        data = json.loads(raw)
        config = cls(Profile(**data["profile"]), data["paths"], data["budgets"],
                     BackupClearance(datetime.fromisoformat(data["checked_at"]),
                                     datetime.fromisoformat(data["clear_until"]), True),
                     data["java_home"], data.get("storage"))
        if config.encode(attempt, sha, host=host) != raw:
            raise ValueError("invalid build handoff identity or schema")
        return config
