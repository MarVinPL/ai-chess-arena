"""#451 B1: isolated fixture-only durable T1/T2 ledger, not a dispatcher.

No production entry point, transport, STOP delivery, terminal release, resume,
or checkpoint storage. Fixture principals/clock/resource map are trusted test
inputs, not real authentication or provider evidence.
"""
from __future__ import annotations

from contextlib import contextmanager, closing
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import secrets
import sqlite3
import stat
import time
try:
    import fcntl
except ImportError:  # Linux fixture only; no Windows/live implementation.
    fcntl = None

from training_backend import (
    AdmissionPermit, AttemptRef, Backend, BackendScope, ContractError,
    CostEvidence, ProfileEvidence, QuotaSnapshot, TrainingRequest,
    SCHEMA, MAX_AGE_SECONDS, _id, _int, _schema, digest, lineage_digest, preflight,
)

CHECKPOINT_STORE_CAP_BYTES = 2_000_000_000
# Existing AttemptRef.valid() bounds generation to interoperable JSON integers.
MAX_GENERATION = 2**53 - 1
_DB_NAME = "training-lifecycle-fixture.sqlite3"
_APP_ID = 0x41544C31
_GUARD_LIMIT = 1024 * 1024
_GUARD_NAME = "training-lifecycle-fixture.guard"
_GUARD_HOLD = "training-lifecycle-fixture.hold"
_DDL = """
CREATE TABLE training_schema(version INTEGER PRIMARY KEY CHECK(version=1));
CREATE TABLE training_store_policy(store_id INTEGER PRIMARY KEY CHECK(store_id=1),
 cap_bytes INTEGER NOT NULL CHECK(cap_bytes=2000000000));
CREATE TABLE training_resources(resource_id TEXT PRIMARY KEY NOT NULL,
 generation_hi INTEGER NOT NULL CHECK(generation_hi BETWEEN 0 AND 9007199254740991));
CREATE TABLE training_resource_map(account_ref TEXT NOT NULL, backend TEXT NOT NULL,
 resource_ref TEXT NOT NULL, resource_id TEXT NOT NULL REFERENCES training_resources,
 PRIMARY KEY(account_ref,backend,resource_ref));
CREATE TABLE training_account_watermarks(account_ref TEXT PRIMARY KEY NOT NULL,
 generation_hi INTEGER NOT NULL DEFAULT 0 CHECK(generation_hi BETWEEN 0 AND 9007199254740991),
 clock_hi INTEGER NOT NULL DEFAULT -1, observation_generation INTEGER NOT NULL DEFAULT 0 CHECK(observation_generation BETWEEN 0 AND 9007199254740991),
 quota_watermark INTEGER NOT NULL DEFAULT -1, cost_watermark INTEGER NOT NULL DEFAULT -1,
 failed_read_boundary INTEGER NOT NULL DEFAULT -1, current_observation_id TEXT,
 quota_digest TEXT, cost_digest TEXT);
CREATE TABLE training_seen_observations(account_ref TEXT NOT NULL REFERENCES training_account_watermarks,
 observation_id TEXT NOT NULL, observation_generation INTEGER NOT NULL,
 quota_digest TEXT NOT NULL, cost_digest TEXT NOT NULL, quota_payload BLOB NOT NULL,
 cost_payload BLOB NOT NULL, PRIMARY KEY(account_ref,observation_id),
 UNIQUE(account_ref,observation_generation));
CREATE TABLE training_fixture_profiles(account_ref TEXT NOT NULL, backend TEXT NOT NULL,
 resource_ref TEXT NOT NULL, profile_id TEXT NOT NULL, profile_digest TEXT NOT NULL,
 profile_payload BLOB NOT NULL, PRIMARY KEY(account_ref,backend,resource_ref,profile_id));
CREATE TABLE training_tasks(task_id TEXT PRIMARY KEY NOT NULL, account_ref TEXT NOT NULL,
 backend TEXT NOT NULL, resource_ref TEXT NOT NULL, lineage_sha256 TEXT NOT NULL,
 current_attempt_id INTEGER REFERENCES training_attempts(id), created_at INTEGER NOT NULL);
CREATE TABLE training_attempts(id INTEGER PRIMARY KEY, task_id TEXT NOT NULL REFERENCES training_tasks,
 account_ref TEXT NOT NULL, operation_id TEXT NOT NULL, external_attempt_id TEXT NOT NULL,
 resource_id TEXT NOT NULL REFERENCES training_resources, mapping_rev INTEGER NOT NULL CHECK(mapping_rev=1),
 lease_id TEXT NOT NULL UNIQUE, generation INTEGER NOT NULL CHECK(generation BETWEEN 1 AND 9007199254740991),
 request_sha256 TEXT NOT NULL, request_payload BLOB NOT NULL,
 permit_sha256 TEXT NOT NULL, evidence_sha256 TEXT NOT NULL, profile_sha256 TEXT NOT NULL,
 observation_id TEXT NOT NULL, observation_generation INTEGER NOT NULL,
 issued_at INTEGER NOT NULL, expires_at INTEGER NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('RESERVED','DISPATCH_PENDING')),
 state_rev INTEGER NOT NULL CHECK(state_rev IN (0,1)),
 dispatch_claim INTEGER NOT NULL CHECK(dispatch_claim IN (0,1)),
 CHECK((state='RESERVED' AND state_rev=0 AND dispatch_claim=0) OR
       (state='DISPATCH_PENDING' AND state_rev=1 AND dispatch_claim=1)),
 UNIQUE(account_ref,operation_id), UNIQUE(account_ref,external_attempt_id), UNIQUE(account_ref,generation));
CREATE TABLE training_active_locks(lock_kind TEXT NOT NULL CHECK(lock_kind IN ('backend','account','resource')),
 lock_key TEXT NOT NULL, attempt_id INTEGER NOT NULL REFERENCES training_attempts,
 generation INTEGER NOT NULL, PRIMARY KEY(lock_kind,lock_key), UNIQUE(attempt_id,lock_kind));
CREATE TABLE training_quota_claims(account_ref TEXT NOT NULL, observation_id TEXT NOT NULL,
 attempt_id INTEGER NOT NULL UNIQUE REFERENCES training_attempts, observation_generation INTEGER NOT NULL,
 seconds_reserved INTEGER NOT NULL CHECK(seconds_reserved>0), runs_reserved INTEGER NOT NULL CHECK(runs_reserved=1),
 dispatch_consumed INTEGER NOT NULL CHECK(dispatch_consumed IN (0,1)),
 settlement_state TEXT NOT NULL CHECK(settlement_state IN ('RESERVED','UNCERTAIN')),
 PRIMARY KEY(account_ref,observation_id));
-- B2 owns insertion, STOP semantics and terminal release; B1 only checks presence.
CREATE TABLE training_stop_intents(attempt_id INTEGER PRIMARY KEY REFERENCES training_attempts,
 stop_id TEXT NOT NULL UNIQUE);
"""

def _canonical(value):
    return json.dumps(asdict(value), sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _schema_rows(db):
    return tuple(db.execute("SELECT type,name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY name"))


with closing(sqlite3.connect(":memory:")) as _schema_db:
    _schema_db.executescript(_DDL)
    _EXPECTED_SCHEMA = _schema_rows(_schema_db)



def _guard_bytes(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


class _AdmissionGuard:
    """Append-only fixture uncertainty barrier, not a second lifecycle ledger.

    A newer clock sample is fsynced before any following SQL statement;
    an observation intent before SQLite is opened for the update. No implicit creation, truncation, repair or compaction.
    The trusted test directory and durable filesystem are part of the boundary.
    """

    def __init__(self, fd, header, accounts):
        self.fd = fd
        self.accounts = accounts
        self.clock = {a: -1 for a in accounts}
        self.pending = {}
        self.last = "0" * 64
        size = os.fstat(fd).st_size
        if not 0 < size <= _GUARD_LIMIT:
            raise ContractError("ADMISSION_GUARD_HOLD")
        os.lseek(fd, 0, os.SEEK_SET)
        raw = bytearray()
        while len(raw) < size:
            part = os.read(fd, size - len(raw))
            if not part:
                raise ContractError("ADMISSION_GUARD_HOLD")
            raw.extend(part)
        if not raw.endswith(b"\n"):
            raise ContractError("ADMISSION_GUARD_HOLD")
        try:
            for i, line in enumerate(raw.splitlines()):
                event, chain = json.loads(line)
                expected = self._line(event)
                if line + b"\n" != expected:
                    raise ContractError("ADMISSION_GUARD_HOLD")
                self.last = chain
                if i == 0:
                    if event != header or _guard_bytes(event) != _guard_bytes(header):
                        raise ContractError("FIXTURE_SCHEMA_OR_MAPPING")
                else:
                    self._apply(event)
        except (ValueError, TypeError, KeyError, OverflowError) as exc:
            if isinstance(exc, ContractError):
                raise
            raise ContractError("ADMISSION_GUARD_HOLD") from exc

    def _line(self, event):
        chain = sha256(self.last.encode() + _guard_bytes(event)).hexdigest()
        return _guard_bytes([event, chain]) + b"\n"

    def _apply(self, event):
        if type(event) is not list or len(event) != 3:
            raise ContractError("ADMISSION_GUARD_HOLD")
        kind, account, boundary = event
        if (type(account) is not str or account not in self.accounts
                or type(boundary) is not int or not -1 <= boundary <= MAX_GENERATION):
            raise ContractError("ADMISSION_GUARD_HOLD")
        if kind == "clock" and boundary > self.clock[account]:
            self.clock[account] = boundary
        elif kind == "observe" and boundary >= self.clock[account]:
            self.clock[account] = boundary
            self.pending[account] = boundary
        elif kind == "committed" and self.pending.get(account) == boundary:
            del self.pending[account]
        else:
            raise ContractError("ADMISSION_GUARD_HOLD")

    def _append(self, event):
        raw = self._line(event)
        if os.fstat(self.fd).st_size + len(raw) > _GUARD_LIMIT:
            raise ContractError("ADMISSION_GUARD_FULL")
        if os.write(self.fd, raw) != len(raw):
            raise ContractError("ADMISSION_GUARD_HOLD")
        os.fsync(self.fd)
        self.last = json.loads(raw)[1]
        self._apply(event)

    def advance(self, account, now):
        if not _int(now) or now < self.clock[account]:
            raise ContractError("CLOCK_REGRESSION")
        if now > self.clock[account]:
            self._append(["clock", account, now])

    def begin_observation(self, account, now):
        prior = self.pending.get(account, -1)
        boundary = max(self.clock[account], now if _int(now) else -1)
        self._append(["observe", account, boundary])
        return prior

    def finish_observation(self, account):
        self._append(["committed", account, self.pending[account]])

@dataclass(frozen=True)
class FixtureReservation:
    permit: AdmissionPermit
    state: str
    state_rev: int

    @property
    def live_allowed(self):
        return False

    @property
    def synthetic(self):
        return True


class IsolatedTrainingLedger:
    """Trusted local fixture harness. Not suitable for untrusted filesystem/clients."""

    def __init__(self, directory, *, operator, observer, reader, resource_map, clock, create=False):
        if (any(x is None for x in (operator, observer, reader))
                or len({id(x) for x in (operator, observer, reader)}) != 3):
            raise ContractError("AUTHORITY_SEPARATION")
        if (type(resource_map) is not dict or not resource_map or len(resource_map)>256
                or any(type(s) is not BackendScope or not s.valid() or not _id(k)
                       for s,k in resource_map.items()) or not callable(clock)):
            raise ContractError("FIXTURE_CONFIGURATION")
        directory = Path(directory)
        if not directory.is_dir() or directory.is_symlink() or type(create) is not bool:
            raise ContractError("FIXTURE_DIRECTORY")
        if fcntl is None:
            raise ContractError("FIXTURE_PLATFORM_HOLD")
        self.path = directory.resolve() / _DB_NAME
        self.guard_path = self.path.with_name(_GUARD_NAME)
        self.hold_path = self.path.with_name(_GUARD_HOLD)
        self._operator, self._observer, self._reader = operator, observer, reader
        self._map, self._clock = dict(resource_map), clock
        if create:
            if (self.guard_path.exists() or self.guard_path.is_symlink()
                    or self.hold_path.exists() or self.hold_path.is_symlink()):
                raise FileExistsError(self.guard_path)
            # Explicit new file only, never migrate/open an existing DB for initialization.
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("PRAGMA foreign_keys=ON")
                db.execute("PRAGMA synchronous=FULL")
                db.executescript(_DDL)
                db.execute(f"PRAGMA application_id={_APP_ID}")
                db.execute("PRAGMA user_version=1")
                db.execute("INSERT INTO training_schema VALUES (1)")
                db.execute("INSERT INTO training_store_policy VALUES (1,?)",(CHECKPOINT_STORE_CAP_BYTES,))
                db.executemany("INSERT INTO training_resources VALUES (?,0)",[(k,) for k in sorted(set(self._map.values()))])
                db.executemany("INSERT INTO training_resource_map VALUES (?,?,?,?)",self._map_rows())
            # A missing guard on reopen is HOLD, never regenerated from SQLite.
            header = self._guard_header()
            raw = _guard_bytes([header, sha256(b"0"*64 + _guard_bytes(header)).hexdigest()]) + b"\n"
            with closing(os.fdopen(os.open(self.guard_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb")) as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            dirfd = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(dirfd)
            finally:
                os.close(dirfd)
        with self._guard():
            self._prepare_db()
            with self._read() as db:
                self._check_integrity(db)
                self._check_reservations(db)

    def _guard_header(self):
        # Before any writable SQLite open, identify the exact fixture file.
        # SQLite header offsets: user_version 60, application_id 68.
        if self.path.is_symlink() or not self.path.is_file():
            raise ContractError("FIXTURE_DATABASE")
        with self.path.open("rb") as stream:
            st = os.fstat(stream.fileno())
            raw = stream.read(100)
        if (not stat.S_ISREG(st.st_mode) or st.st_nlink != 1
                or len(raw) != 100 or raw[:16] != b"SQLite format 3\x00"
                or int.from_bytes(raw[60:64], "big") != 1
                or int.from_bytes(raw[68:72], "big") != _APP_ID):
            raise ContractError("FIXTURE_DATABASE")
        return {"schema": 1, "device": st.st_dev, "inode": st.st_ino,
                "mapping": sha256(_guard_bytes(self._map_rows())).hexdigest()}

    @contextmanager
    def _guard(self):
        fd = None
        try:
            if self.hold_path.exists() or self.hold_path.is_symlink():
                raise ContractError("ADMISSION_GUARD_HOLD")
            fd = os.open(self.guard_path, os.O_RDWR | os.O_APPEND | os.O_NOFOLLOW)
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_mode & 0o077:
                raise ContractError("ADMISSION_GUARD_HOLD")
            deadline = time.monotonic() + 2
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise ContractError("ADMISSION_GUARD_BUSY")
                    time.sleep(0.01)
            if self.hold_path.exists() or self.hold_path.is_symlink():
                raise ContractError("ADMISSION_GUARD_HOLD")
            guard = _AdmissionGuard(fd, self._guard_header(), {s.account_ref for s in self._map})
            yield guard
        except OSError as exc:
            raise ContractError("ADMISSION_GUARD_HOLD") from exc
        finally:
            if fd is not None:
                os.close(fd)

    def _latch_guard_hold(self):
        # If an authorized observation cannot even record its intent, retain a
        # permanent fixture HOLD. Never remove this marker automatically.
        try:
            fd = os.open(self.hold_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            return
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        dirfd = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dirfd)
        finally:
            os.close(dirfd)

    def _sample_clock(self):
        try:
            return self._clock()
        except Exception:
            return None

    @staticmethod
    def _check_integrity(db):
        if db.execute("PRAGMA quick_check").fetchall()!=[("ok",)] or db.execute("PRAGMA foreign_key_check").fetchone():
            raise ContractError("DATABASE_HOLD")

    def _prepare_db(self):
        # A normal read-only preflight cannot roll back a hot journal.
        # Recovery is allowed ONLY under the verified, inode-bound fixture guard.
        try:
            with self._read():
                pass
        except ContractError as exc:
            if getattr(exc.__cause__, "sqlite_errorcode", None) != sqlite3.SQLITE_READONLY_ROLLBACK:
                raise
            with self._connection("rw") as db:
                self._check_integrity(db)
                self._check_reservations(db)

    def _map_rows(self):
        return sorted((s.account_ref,s.backend.value,s.resource_ref,k) for s,k in self._map.items())

    def _validate_db(self,db):
        if (db.execute("PRAGMA application_id").fetchone()!=(_APP_ID,)
                or db.execute("PRAGMA user_version").fetchone()!=(1,)
                or _schema_rows(db)!=_EXPECTED_SCHEMA
                or db.execute("SELECT version FROM training_schema").fetchall()!=[(1,)]
                or db.execute("SELECT * FROM training_store_policy").fetchall()!=[(1,CHECKPOINT_STORE_CAP_BYTES)]
                or db.execute("SELECT * FROM training_resource_map ORDER BY account_ref,backend,resource_ref").fetchall()!=self._map_rows()
                or db.execute("SELECT resource_id FROM training_resources ORDER BY resource_id").fetchall()!=[(k,) for k in sorted(set(self._map.values()))]):
            raise ContractError("FIXTURE_SCHEMA_OR_MAPPING")

    def _check_reservations(self, db):
        """B1 has no terminal release: all existing attempts must own 3 locks."""
        self._check_integrity(db)
        attempts = db.execute("""SELECT a.id,a.task_id,a.account_ref,a.operation_id,a.external_attempt_id,
            a.resource_id,a.generation,a.request_sha256,a.request_payload,a.observation_id,
            a.observation_generation,a.dispatch_claim,a.lease_id,a.permit_sha256,a.evidence_sha256,
            a.profile_sha256,a.issued_at,a.expires_at,t.account_ref,t.backend,t.resource_ref,
            t.lineage_sha256,t.current_attempt_id
            FROM training_attempts a LEFT JOIN training_tasks t ON t.task_id=a.task_id""").fetchall()
        if db.execute("SELECT count(*) FROM training_tasks").fetchone()[0] != len(attempts):
            raise ContractError("RESERVATION_INCONSISTENT")
        expected_locks, expected_claims = set(), set()
        try:
            for (aid,task,account,op,attempt,resource,gen,request_sha,payload,oid,og,claimed,
                 lease,permit_sha,evidence_sha,profile_sha,issued,expires,ta,backend,ref,lineage,head) in attempts:
                scope = BackendScope(account, Backend(backend), ref)
                request = json.loads(payload)
                plan = request["plan"]
                rref = AttemptRef(scope,task,op,attempt,lease,gen)
                permit = AdmissionPermit(SCHEMA,"submit",request_sha,evidence_sha,rref,issued,expires,oid,og,profile_sha)
                if (not scope.valid() or not rref.valid() or scope.backend is not Backend.ZEROGPU
                        or ta != account or head != aid or self._map.get(scope) != resource
                        or _guard_bytes(request) != payload or sha256(payload).hexdigest() != request_sha
                        or (request["task_id"],request["account_ref"],request["backend"],request["resource_ref"],
                            request["operation_id"],request["attempt_id"]) != (task,account,backend,ref,op,attempt)
                        or digest(permit) != permit_sha or type(plan["allocations"]) is not int or plan["allocations"] != 1
                        or plan["hardware"] not in ("large","xlarge")
                        or not _int(plan["work_seconds"],1,86400) or not _int(plan["reserve_seconds"],1,86400)):
                    raise ContractError("RESERVATION_INCONSISTENT")
                del request["operation_id"], request["attempt_id"]
                if sha256(_guard_bytes(request)).hexdigest() != lineage:
                    raise ContractError("RESERVATION_INCONSISTENT")
                if (db.execute("SELECT generation_hi FROM training_resources WHERE resource_id=?",(resource,)).fetchone()!=(gen,)
                        or db.execute("SELECT generation_hi FROM training_account_watermarks WHERE account_ref=?",(account,)).fetchone()!=(gen,)
                        or db.execute("SELECT observation_generation FROM training_seen_observations WHERE account_ref=? AND observation_id=?",(account,oid)).fetchone()!=(og,)):
                    raise ContractError("RESERVATION_INCONSISTENT")
                expected_locks.update((kind,key,aid,gen) for kind,key in (("backend",backend),("account",account),("resource",resource)))
                seconds = (plan["work_seconds"]+plan["reserve_seconds"])*(2 if plan["hardware"]=="xlarge" else 1)
                expected_claims.add((account,oid,aid,og,seconds,1,claimed,"UNCERTAIN" if claimed else "RESERVED"))
        except (ValueError, TypeError, KeyError, OverflowError) as exc:
            if isinstance(exc, ContractError):
                raise
            raise ContractError("RESERVATION_INCONSISTENT") from exc
        if (set(db.execute("SELECT * FROM training_active_locks")) != expected_locks
                or set(db.execute("SELECT * FROM training_quota_claims")) != expected_claims):
            raise ContractError("RESERVATION_INCONSISTENT")

    @contextmanager
    def _connection(self,mode):
        if not self.path.is_file() or self.path.is_symlink():
            raise ContractError("FIXTURE_DATABASE")
        try:
            with closing(sqlite3.connect(self.path.as_uri()+"?mode="+mode, uri=True, timeout=2)) as db:
                db.execute("PRAGMA foreign_keys=ON")
                if mode=="rw":
                    db.execute("PRAGMA synchronous=FULL")
                db.execute("BEGIN IMMEDIATE" if mode=="rw" else "BEGIN")
                self._validate_db(db)
                with db:
                    yield db
        except sqlite3.Error as exc:
            raise ContractError("DATABASE_HOLD") from exc

    def _read(self):
        return self._connection("ro")

    @contextmanager
    def _write(self):
        # Reject foreign DB/schema with read-only open before acquiring writer.
        self._prepare_db()
        with self._connection("rw") as db:
            yield db

    def _auth(self,authority,expected,scope):
        if authority is not expected or type(scope) is not BackendScope or not scope.valid() or scope not in self._map:
            raise ContractError("UNAUTHORIZED")

    @staticmethod
    def _account(db,account):
        db.execute("INSERT OR IGNORE INTO training_account_watermarks(account_ref) VALUES (?)",(account,))

    def _time(self,db,account,guard,now):
        # Record the observed clock before even the first SQL statement.
        try:
            guard.advance(account, now)
        except (ContractError, OSError) as exc:
            if not isinstance(exc, ContractError) or str(exc) != "CLOCK_REGRESSION":
                self._latch_guard_hold()
            raise
        self._account(db,account)
        hi=db.execute("SELECT clock_hi FROM training_account_watermarks WHERE account_ref=?",(account,)).fetchone()[0]
        if not _int(now) or now<hi:
            raise ContractError("CLOCK_REGRESSION")
        db.execute("UPDATE training_account_watermarks SET clock_hi=? WHERE account_ref=?",(now,account))
        return now

    @contextmanager
    def _timed(self,db,account,guard):
        # A rejected request must not roll back an already observed clock high-water mark.
        now=self._time(db,account,guard,self._sample_clock())
        db.execute("SAVEPOINT action")
        try:
            yield now
        except ContractError:
            db.execute("ROLLBACK TO action")
            db.execute("RELEASE action")
            db.commit()
            raise
        else:
            db.execute("RELEASE action")

    def observe_fixture(self,scope,quota,cost,*,authority):
        """Persist latest pair or a failed-read boundary, using #615 evidence types."""
        # No unauthorized caller can create a persistent uncertainty marker.
        self._auth(authority,self._observer,scope)
        recorded=False
        try:
            with self._guard() as guard:
                self._auth(authority,self._observer,scope)
                account=scope.account_ref
                now=self._sample_clock()
                prior=guard.begin_observation(account,now)
                recorded=True
                error=self._observe_transaction(scope,quota,cost,guard,now,prior)
                # Only a successfully committed update (including durable rejection)
                # can clear the external uncertainty barrier.
                guard.finish_observation(account)
        except (ContractError, OSError):
            if not recorded:
                self._latch_guard_hold()
            raise
        if error is not None:
            raise error

    def _observe_transaction(self,scope,quota,cost,guard,now,prior):
        error=None
        with self._write() as db:
            account=scope.account_ref
            self._account(db,account)
            db.execute("""UPDATE training_account_watermarks SET observation_generation=min(observation_generation+1,9007199254740991),
                current_observation_id=NULL,quota_digest=NULL,cost_digest=NULL WHERE account_ref=?""",(account,))
            og,qhi,chi,failed=db.execute("""SELECT observation_generation,quota_watermark,cost_watermark,failed_read_boundary
                FROM training_account_watermarks WHERE account_ref=?""",(account,)).fetchone()
            try:
                now=self._time(db,account,guard,now)
                failed=max(failed,prior)
                if (og>=MAX_GENERATION or scope.backend is not Backend.ZEROGPU or type(quota) is not QuotaSnapshot or not quota.valid()
                    or quota.account_ref!=account or quota.resource_ref!=scope.resource_ref
                    or not 0<=now-quota.observed_at<=MAX_AGE_SECONDS or quota.observed_at<=max(qhi,failed)
                    or type(cost) is not CostEvidence or not _schema(cost.schema)
                    or cost.account_ref!=account or cost.resource_ref!=scope.resource_ref or cost.backend is not scope.backend
                    or cost.hardware!=quota.hardware or cost.evidence_origin!="SYNTHETIC_FIXTURE"
                    or not _int(cost.observed_at) or not 0<=now-cost.observed_at<=MAX_AGE_SECONDS
                    or cost.observed_at<=max(chi,failed)
                    or db.execute("SELECT 1 FROM training_seen_observations WHERE account_ref=? AND observation_id=?",(account,quota.observation_id)).fetchone()):
                    raise ContractError("OBSERVATION_INVALID_OR_REPLAY")
                qd,cd=digest(quota),digest(cost)
                qb,cb=_canonical(quota),_canonical(cost)
                if len(qb)>65536 or len(cb)>65536:
                    raise ContractError("OBSERVATION_TOO_LARGE")
                db.execute("INSERT INTO training_seen_observations VALUES (?,?,?,?,?,?,?)",(account,quota.observation_id,og,qd,cd,qb,cb))
                db.execute("""UPDATE training_account_watermarks SET quota_watermark=?,cost_watermark=?,
                    current_observation_id=?,quota_digest=?,cost_digest=? WHERE account_ref=?""",
                    (quota.observed_at,cost.observed_at,quota.observation_id,qd,cd,account))
            except (ContractError,TypeError,ValueError) as exc:
                db.execute("UPDATE training_account_watermarks SET failed_read_boundary=max(failed_read_boundary,clock_hi,?) WHERE account_ref=?",(max(prior,guard.clock[account]),account))
                error=exc if isinstance(exc,ContractError) else ContractError("OBSERVATION_INVALID_OR_REPLAY")
        return error

    def register_fixture_profile(self,request,profile,*,authority):
        self._request(request)
        with self._guard(), self._write() as db:
            self._auth(authority,self._observer,request.scope)
            if type(profile) is not ProfileEvidence or not profile.matches(request):
                raise ContractError("PROFILE_UNQUALIFIED")
            key=(*self._scope_key(request.scope),request.profile_id)
            value=(digest(profile),_canonical(profile))
            if len(value[1])>65536:
                raise ContractError("PROFILE_TOO_LARGE")
            row=db.execute("SELECT profile_digest,profile_payload FROM training_fixture_profiles WHERE account_ref=? AND backend=? AND resource_ref=? AND profile_id=?",key).fetchone()
            if row and row!=value:
                raise ContractError("PROFILE_IMMUTABLE")
            db.execute("INSERT OR IGNORE INTO training_fixture_profiles VALUES (?,?,?,?,?,?)",(*key,*value))

    @staticmethod
    def _scope_key(scope):
        return scope.account_ref,scope.backend.value,scope.resource_ref

    @staticmethod
    def _request(request):
        if type(request) is not TrainingRequest or not request.valid():
            raise ContractError("INVALID_REQUEST")
        if len(_canonical(request))>65536:
            raise ContractError("REQUEST_TOO_LARGE")

    def _eligible(self,db,r,q,c,p,now):
        decision=preflight(r,q,c,now,p)
        if decision.verdict!="MOCK_ELIGIBLE" or decision.live_allowed or r.plan.allocations!=1:
            raise ContractError("PREFLIGHT_HOLD")
        key=(*self._scope_key(r.scope),r.profile_id)
        if db.execute("SELECT profile_digest,profile_payload FROM training_fixture_profiles WHERE account_ref=? AND backend=? AND resource_ref=? AND profile_id=?",key).fetchone()!=(digest(p),_canonical(p)):
            raise ContractError("PROFILE_UNQUALIFIED")
        obs=db.execute("""SELECT observation_generation,current_observation_id,quota_digest,cost_digest
            FROM training_account_watermarks WHERE account_ref=?""",(r.account_ref,)).fetchone()
        if not obs or obs[0]>=MAX_GENERATION or obs[1:]!=(q.observation_id,digest(q),digest(c)):
            raise ContractError("OBSERVATION_SUPERSEDED")
        if db.execute("""SELECT observation_generation,quota_digest,cost_digest,quota_payload,cost_payload
                FROM training_seen_observations WHERE account_ref=? AND observation_id=?""",
                (r.account_ref,q.observation_id)).fetchone()!=(obs[0],digest(q),digest(c),_canonical(q),_canonical(c)):
            raise ContractError("OBSERVATION_LEDGER_MISMATCH")
        return decision,obs[0]

    @staticmethod
    def _row(db,r):
        return db.execute("""SELECT id,task_id,external_attempt_id,lease_id,generation,request_sha256,
            evidence_sha256,profile_sha256,observation_id,observation_generation,issued_at,expires_at,
            permit_sha256,state,state_rev,resource_id,request_payload FROM training_attempts
            WHERE account_ref=? AND operation_id=?""",(r.account_ref,r.operation_id)).fetchone()

    @staticmethod
    def _receipt(r,row):
        if (row[1]!=r.task_id or row[2]!=r.attempt_id or row[5]!=digest(r) or row[16]!=_canonical(r)):
            raise ContractError("ID_CONFLICT")
        ref=AttemptRef(r.scope,r.task_id,r.operation_id,r.attempt_id,row[3],row[4])
        permit=AdmissionPermit(SCHEMA,"submit",row[5],row[6],ref,row[10],row[11],row[8],row[9],row[7])
        if not ref.valid() or digest(permit)!=row[12]:
            raise ContractError("LEDGER_BINDING")
        return FixtureReservation(permit,row[13],row[14])

    @staticmethod
    def _locks(r,resource):
        return (("backend",r.backend.value),("account",r.account_ref),("resource",resource))

    def reserve(self,r,q,c,p,*,authority):
        """T1: record one synthetic reservation. No execution side effect."""
        self._request(r)
        with self._guard() as guard, self._write() as db:
            self._auth(authority,self._operator,r.scope)
            self._check_reservations(db)
            row=self._row(db,r)
            if row:
                return self._receipt(r,row)
            with self._timed(db,r.account_ref,guard) as now:
                if db.execute("SELECT 1 FROM training_attempts WHERE account_ref=? AND external_attempt_id=?",(r.account_ref,r.attempt_id)).fetchone():
                    raise ContractError("ID_CONFLICT")
                if db.execute("SELECT 1 FROM training_tasks WHERE task_id=?",(r.task_id,)).fetchone():
                    raise ContractError("TASK_REQUIRES_RESUME")
                if self.hold_path.exists() or self.hold_path.is_symlink():
                    raise ContractError("ADMISSION_GUARD_HOLD")
                if r.account_ref in guard.pending:
                    raise ContractError("OBSERVATION_UNCERTAIN")
                decision,og=self._eligible(db,r,q,c,p,now)
                resource=self._map[r.scope]
                locks=self._locks(r,resource)
                if any(db.execute("SELECT 1 FROM training_active_locks WHERE lock_kind=? AND lock_key=?",k).fetchone() for k in locks):
                    raise ContractError("RESOURCE_BUSY")
                if db.execute("SELECT 1 FROM training_quota_claims WHERE account_ref=? AND observation_id=?",(r.account_ref,q.observation_id)).fetchone():
                    raise ContractError("QUOTA_OBSERVATION_REPLAY")
                ah=db.execute("SELECT generation_hi FROM training_account_watermarks WHERE account_ref=?",(r.account_ref,)).fetchone()[0]
                rh=db.execute("SELECT generation_hi FROM training_resources WHERE resource_id=?",(resource,)).fetchone()[0]
                generation=max(ah,rh)+1
                if generation>MAX_GENERATION:
                    raise ContractError("GENERATION_EXHAUSTED")
                ref=AttemptRef(r.scope,r.task_id,r.operation_id,r.attempt_id,secrets.token_hex(32),generation)
                permit=AdmissionPermit(SCHEMA,"submit",digest(r),decision.evidence_sha256,ref,now,decision.valid_until,q.observation_id,og,digest(p))
                db.execute("INSERT INTO training_tasks VALUES (?,?,?,?,?,NULL,?)",(r.task_id,*self._scope_key(r.scope),lineage_digest(r),now))
                cur=db.execute("""INSERT INTO training_attempts(task_id,account_ref,operation_id,external_attempt_id,resource_id,mapping_rev,
                    lease_id,generation,request_sha256,request_payload,permit_sha256,evidence_sha256,profile_sha256,observation_id,
                    observation_generation,issued_at,expires_at,state,state_rev,dispatch_claim)
                    VALUES (?,?,?,?,?,1,?,?,?,?,?,?,?,?,?,?,?,'RESERVED',0,0)""",
                    (r.task_id,r.account_ref,r.operation_id,r.attempt_id,resource,ref.lease_id,generation,digest(r),_canonical(r),
                     digest(permit),permit.evidence_sha256,permit.profile_sha256,q.observation_id,og,now,permit.expires_at))
                aid=cur.lastrowid
                db.execute("UPDATE training_tasks SET current_attempt_id=? WHERE task_id=?",(aid,r.task_id))
                db.executemany("INSERT INTO training_active_locks VALUES (?,?,?,?)",[(k,v,aid,generation) for k,v in locks])
                # Same #615 charge formula; authoritative quota checks are preflight().
                seconds=(r.plan.work_seconds+r.plan.reserve_seconds)*(2 if r.plan.hardware=="xlarge" else 1)*r.plan.allocations
                db.execute("INSERT INTO training_quota_claims VALUES (?,?,?,?,?,?,0,'RESERVED')",(r.account_ref,q.observation_id,aid,og,seconds,r.plan.allocations))
                db.execute("UPDATE training_resources SET generation_hi=? WHERE resource_id=?",(generation,resource))
                db.execute("UPDATE training_account_watermarks SET generation_hi=? WHERE account_ref=?",(generation,r.account_ref))
                receipt=self._receipt(r,self._row(db,r))
                if self.hold_path.exists() or self.hold_path.is_symlink():
                    raise ContractError("ADMISSION_GUARD_HOLD")
                return receipt

    def read(self,r,*,authority):
        self._request(r)
        with self._guard(), self._read() as db:
            self._auth(authority,self._reader,r.scope)
            row=self._row(db,r)
            return self._receipt(r,row) if row else None

    def claim_fixture(self,r,permit,q,c,p,*,expected_rev,authority):
        """T2: consume a synthetic claim, never call a backend or grant live START."""
        self._request(r)
        with self._guard() as guard, self._write() as db:
            self._auth(authority,self._operator,r.scope)
            with self._timed(db,r.account_ref,guard) as now:
                row=self._row(db,r)
                if row is None:
                    raise ContractError("ATTEMPT_UNKNOWN")
                receipt=self._receipt(r,row)
                if (type(permit) is not AdmissionPermit or permit.synthetic is not True
                        or type(permit.ref) is not AttemptRef or not permit.ref.valid()
                        or permit!=receipt.permit or digest(permit)!=digest(receipt.permit)
                        or type(expected_rev) is not int or expected_rev!=0 or receipt.state_rev!=expected_rev):
                    raise ContractError("CLAIM_FENCED")
                aid=row[0]
                if db.execute("SELECT 1 FROM training_stop_intents WHERE attempt_id=?",(aid,)).fetchone():
                    raise ContractError("STOP_LATCHED")
                if not permit.issued_at<=now<=permit.expires_at:
                    raise ContractError("PERMIT_EXPIRED")
                if self.hold_path.exists() or self.hold_path.is_symlink():
                    raise ContractError("ADMISSION_GUARD_HOLD")
                if r.account_ref in guard.pending:
                    raise ContractError("OBSERVATION_UNCERTAIN")
                decision,og=self._eligible(db,r,q,c,p,now)
                if og!=permit.observation_generation or decision.evidence_sha256!=permit.evidence_sha256 or digest(p)!=permit.profile_sha256:
                    raise ContractError("OBSERVATION_SUPERSEDED")
                if db.execute("SELECT account_ref,backend,resource_ref,lineage_sha256,current_attempt_id FROM training_tasks WHERE task_id=?",(r.task_id,)).fetchone()!=(*self._scope_key(r.scope),lineage_digest(r),aid):
                    raise ContractError("CLAIM_FENCED")
                locks=set(db.execute("SELECT lock_kind,lock_key,generation FROM training_active_locks WHERE attempt_id=?",(aid,)))
                if locks!={(k,v,permit.ref.generation) for k,v in self._locks(r,row[15])} or row[15]!=self._map[r.scope]:
                    raise ContractError("CLAIM_FENCED")
                if (db.execute("SELECT generation_hi FROM training_resources WHERE resource_id=?",(row[15],)).fetchone()!=(permit.ref.generation,)
                    or db.execute("SELECT generation_hi FROM training_account_watermarks WHERE account_ref=?",(r.account_ref,)).fetchone()!=(permit.ref.generation,)):
                    raise ContractError("CLAIM_FENCED")
                seconds=(r.plan.work_seconds+r.plan.reserve_seconds)*(2 if r.plan.hardware=="xlarge" else 1)*r.plan.allocations
                if db.execute("SELECT account_ref,observation_id,observation_generation,seconds_reserved,runs_reserved,dispatch_consumed,settlement_state FROM training_quota_claims WHERE attempt_id=?",(aid,)).fetchone()!=(r.account_ref,permit.quota_observation_id,og,seconds,r.plan.allocations,0,"RESERVED"):
                    raise ContractError("QUOTA_CLAIM_FENCED")
                self._check_reservations(db)
                if self.hold_path.exists() or self.hold_path.is_symlink():
                    raise ContractError("ADMISSION_GUARD_HOLD")
                if db.execute("UPDATE training_quota_claims SET dispatch_consumed=1,settlement_state='UNCERTAIN' WHERE attempt_id=? AND account_ref=? AND observation_id=? AND observation_generation=? AND dispatch_consumed=0",
                              (aid,r.account_ref,permit.quota_observation_id,og)).rowcount!=1:
                    raise ContractError("QUOTA_CLAIM_FENCED")
                if db.execute("UPDATE training_attempts SET state='DISPATCH_PENDING',state_rev=1,dispatch_claim=1 WHERE id=? AND generation=? AND state_rev=0 AND dispatch_claim=0",
                              (aid,permit.ref.generation)).rowcount!=1:
                    raise ContractError("CLAIM_FENCED")
                receipt=self._receipt(r,self._row(db,r))
                if self.hold_path.exists() or self.hold_path.is_symlink():
                    raise ContractError("ADMISSION_GUARD_HOLD")
                return receipt
