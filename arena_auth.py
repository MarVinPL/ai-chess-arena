"""Small, dependency-free password login and signed-cookie sessions for the Arena web UI."""
from __future__ import annotations
import base64, getpass, hashlib, hmac, ipaddress, os, re, secrets, sys, threading, time
from http.cookies import SimpleCookie

COOKIE_NAME = "arena_session"
SESSION_TTL_SECONDS = 8 * 60 * 60
PBKDF2_ITERATIONS = 600_000
LOGIN_WINDOW_SECONDS = 10 * 60
LOGIN_MAX_FAILURES = 5
_failures = {}
_failures_lock = threading.Lock()

def _b64e(value):
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")

def _b64d(value):
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))

def hash_password(password, salt=None):
    if not isinstance(password, str) or len(password) < 16:
        raise ValueError("Hasło musi mieć co najmniej 16 znaków")
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return "pbkdf2_sha256$" + str(PBKDF2_ITERATIONS) + "$" + _b64e(salt) + "$" + _b64e(digest)

def _password_hash_parts():
    try:
        algorithm, rounds, salt, digest = os.environ.get("ARENA_AUTH_PASSWORD_HASH", "").split("$", 3)
        iterations = int(rounds)
        salt_bytes, digest_bytes = _b64d(salt), _b64d(digest)
        if algorithm != "pbkdf2_sha256" or iterations < 300_000 or len(salt_bytes) < 16 or len(digest_bytes) != 32:
            return None
        return iterations, salt_bytes, digest_bytes
    except Exception:
        return None

def _session_secret():
    try:
        value = _b64d(os.environ.get("ARENA_AUTH_SESSION_SECRET", ""))
        return value if len(value) >= 32 else None
    except Exception:
        return None

def is_configured():
    return bool(os.environ.get("ARENA_AUTH_USERNAME") and _password_hash_parts()
                and _session_secret() and os.environ.get("ARENA_AUTH_ORIGIN", "").startswith("https://"))

def verify_password(password):
    parts = _password_hash_parts()
    if not parts or not isinstance(password, str):
        return False
    iterations, salt, expected = parts
    try:
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    except UnicodeError:
        return False
    return hmac.compare_digest(actual, expected)

def login_allowed(remote_key, now=None):
    # Atomically reserve an attempt before password derivation to prevent
    # concurrent requests from bypassing the per-client limit.
    now = time.monotonic() if now is None else now
    with _failures_lock:
        started, count = _failures.get(remote_key, (now, 0))
        if now - started >= LOGIN_WINDOW_SECONDS:
            started, count = now, 0
        if count >= LOGIN_MAX_FAILURES:
            return False
        if remote_key not in _failures and len(_failures) >= 4096:
            for key, (stamp, _) in list(_failures.items()):
                if now - stamp >= LOGIN_WINDOW_SECONDS:
                    _failures.pop(key, None)
            while len(_failures) >= 4096:
                _failures.pop(next(iter(_failures)))
        _failures[remote_key] = (started, count + 1)
        return True

def record_failure(remote_key, now=None):
    now = time.monotonic() if now is None else now
    with _failures_lock:
        started, count = _failures.get(remote_key, (now, 0))
        if now - started >= LOGIN_WINDOW_SECONDS:
            started, count = now, 0
        _failures[remote_key] = (started, count + 1)

def clear_failures(remote_key):
    with _failures_lock:
        _failures.pop(remote_key, None)

def client_key(forwarded_for, peer_address):
    # The backend binds to loopback and is reachable publicly only through Caddy.
    # Caddy appends the actual client address to X-Forwarded-For; trust its last value.
    candidate = str(forwarded_for or "").split(",")[-1].strip()
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        try:
            return str(ipaddress.ip_address(str(peer_address)))
        except ValueError:
            return "unknown"

def check_login(username, password, remote_key):
    if not is_configured():
        return False, "not_configured"
    if not login_allowed(remote_key):
        return False, "rate_limited"
    user_ok = hmac.compare_digest(
        str(username).encode("utf-8"), os.environ["ARENA_AUTH_USERNAME"].encode("utf-8"))
    password_ok = verify_password(password)
    if user_ok and password_ok:
        clear_failures(remote_key)
        return True, "ok"
    return False, "invalid_credentials"

def create_session_token(username, now=None):
    secret = _session_secret()
    if not secret:
        raise RuntimeError("Brak prawidłowego sekretu sesji")
    issued = int(time.time() if now is None else now)
    nonce = secrets.token_urlsafe(18)
    message = f"{username}:{issued}:{nonce}".encode("utf-8")
    signature = _b64e(hmac.new(secret, message, hashlib.sha256).digest())
    return f"{issued}.{nonce}.{signature}"

def session_user(cookie_header, now=None):
    if not is_configured() or not cookie_header:
        return None
    try:
        cookie = SimpleCookie()
        cookie.load(cookie_header)
        token = cookie[COOKIE_NAME].value
        issued_text, nonce, signature = token.split(".", 2)
        issued = int(issued_text)
        current = int(time.time() if now is None else now)
        if issued > current + 60 or current - issued > SESSION_TTL_SECONDS:
            return None
        username = os.environ["ARENA_AUTH_USERNAME"]
        message = f"{username}:{issued}:{nonce}".encode("utf-8")
        expected = _b64e(hmac.new(_session_secret(), message, hashlib.sha256).digest())
        return username if hmac.compare_digest(signature, expected) else None
    except Exception:
        return None

def session_cookie(token):
    return f"{COOKIE_NAME}={token}; Path=/; Max-Age={SESSION_TTL_SECONDS}; HttpOnly; Secure; SameSite=Strict"

def expired_cookie():
    return f"{COOKIE_NAME}=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Strict"

def origin_allowed(origin):
    expected = os.environ.get("ARENA_AUTH_ORIGIN", "")
    if not expected or not origin:
        return False
    try:
        return hmac.compare_digest(origin.rstrip("/").encode("utf-8"), expected.rstrip("/").encode("utf-8"))
    except UnicodeError:
        return False

def generate_env_file(path):
    username = input("Login [arena]: ").strip() or "arena"
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", username):
        raise SystemExit("Login może zawierać tylko litery ASCII, cyfry, kropkę, podkreślenie i myślnik")
    password = getpass.getpass("Nowe hasło (minimum 16 znaków): ")
    confirmation = getpass.getpass("Powtórz hasło: ")
    if len(password) > 1024:
        raise SystemExit("Hasło jest zbyt długie (maksymalnie 1024 znaki)")
    if not hmac.compare_digest(password, confirmation):
        raise SystemExit("Hasła nie są identyczne")
    password_hash = hash_password(password)
    session_secret = _b64e(secrets.token_bytes(48))
    content = (f"ARENA_AUTH_USERNAME={username}\n"
               f"ARENA_AUTH_PASSWORD_HASH={password_hash}\n"
               f"ARENA_AUTH_SESSION_SECRET={session_secret}\n"
               "ARENA_AUTH_ORIGIN=https://arena.148-113-182-137.sslip.io\n")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write(content)
    print(f"Zapisano konfigurację logowania do {path} (tryb 0600).")

# V2 foundation (#692): not wired into the HTTP composition root.
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
import sqlite3
from urllib.parse import urlsplit

V2_COOKIE_NAME = "__Host-arena_session_v2"
_V2_TTL_NS = SESSION_TTL_SECONDS * 1_000_000_000
_TOKEN_V2 = re.compile(r"[A-Za-z0-9_-]{43}\Z")
_LOGIN_V2 = re.compile(r"[a-z0-9._-]{1,128}\Z")


class WebRole(Enum):
    VIEWER = "VIEWER"
    OPERATOR = "OPERATOR"
    ADMIN = "ADMIN"


@dataclass(frozen=True)
class WebPrincipal:
    account_id: str
    username: str
    role: WebRole
    generation: int


@dataclass(frozen=True)
class V2Credentials:
    token: str = field(repr=False)
    csrf: str = field(repr=False)


class V2Unavailable(RuntimeError):
    """The V2 authority cannot establish its prerequisites."""


def _v2_password_parts(encoded):
    try:
        if not isinstance(encoded, str) or len(encoded) > 256:
            return None
        algorithm, rounds, salt, digest = encoded.split("$")
        n = int(rounds)
        s, d = _b64d(salt), _b64d(digest)
        if (algorithm == "pbkdf2_sha256" and 300_000 <= n <= 2_000_000
                and 16 <= len(s) <= 64 and len(d) == 32
                and _b64e(s) == salt and _b64e(d) == digest):
            return n, s, d
    except (AttributeError, ValueError, TypeError):
        pass
    return None


def _v2_digest(token):
    if not isinstance(token, str) or not _TOKEN_V2.fullmatch(token):
        return None
    return hashlib.sha256(token.encode("ascii")).digest()


def _v2_cookie_token(header):
    # Caller must reject multiple HTTP Cookie headers before joining them.
    if not isinstance(header, str) or len(header) > 4096 or "\r" in header or "\n" in header:
        return None
    values = []
    for part in header.split(";"):
        name, sep, value = part.strip().partition("=")
        if name.strip() == V2_COOKIE_NAME:
            if not sep or name != V2_COOKIE_NAME:
                return None
            values.append(value)
    return values[0] if len(values) == 1 and _v2_digest(values[0]) else None


def v2_session_cookie(token):
    if _v2_digest(token) is None:
        raise ValueError("Invalid V2 token")
    return f"{V2_COOKIE_NAME}={token}; Path=/; Max-Age={SESSION_TTL_SECONDS}; HttpOnly; Secure; SameSite=Strict"


def v2_expired_cookie():
    """Expiry header for the V2 cookie; it is not proof that a session was revoked."""
    return f"{V2_COOKIE_NAME}=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Strict"


_V2_DDL = (
    """CREATE TABLE web_accounts_v2 (
        account_id TEXT PRIMARY KEY NOT NULL CHECK(length(account_id)=32 AND account_id NOT GLOB '*[^a-f0-9]*'),
        username TEXT UNIQUE NOT NULL CHECK(length(username) BETWEEN 1 AND 128 AND username NOT GLOB '*[^a-z0-9._-]*'),
        password_hash TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'VIEWER'
          CHECK(role IN ('ADMIN','OPERATOR','VIEWER')),
        active INTEGER NOT NULL CHECK(active IN (0,1)),
        generation INTEGER NOT NULL CHECK(generation BETWEEN 0 AND 9223372036854775806),
        CHECK(username != 'arena' OR (role='ADMIN' AND active=1)))""",
    """CREATE TABLE web_epoch_v2 (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1), epoch TEXT NOT NULL)""",
    """CREATE TABLE web_sessions_v2 (
        digest BLOB PRIMARY KEY NOT NULL CHECK(length(digest)=32),
        csrf_digest BLOB NOT NULL CHECK(length(csrf_digest)=32),
        account_id TEXT NOT NULL REFERENCES web_accounts_v2(account_id),
        generation INTEGER NOT NULL, epoch TEXT NOT NULL,
        issued_ns INTEGER NOT NULL, expires_ns INTEGER NOT NULL,
        revoked INTEGER NOT NULL DEFAULT 0 CHECK(revoked IN (0,1)))""",
    """CREATE TRIGGER web_account_no_delete_v2 BEFORE DELETE ON web_accounts_v2
        BEGIN SELECT RAISE(ABORT,'account deletion forbidden'); END""",
    """CREATE TRIGGER web_account_generation_v2 BEFORE UPDATE ON web_accounts_v2
        WHEN NEW.account_id != OLD.account_id OR NEW.username != OLD.username
        OR NEW.generation < OLD.generation OR
        ((NEW.password_hash != OLD.password_hash OR NEW.role != OLD.role OR NEW.active != OLD.active)
           AND NEW.generation != OLD.generation + 1)
        BEGIN SELECT RAISE(ABORT,'account generation invariant'); END""",
)


# Created on the first account change: databases installed before account
# management existed have no audit table, and reads never create one.
_V2_AUDIT_DDL = (
    """CREATE TABLE IF NOT EXISTS web_account_audit_v2 (
        id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER NOT NULL,
        actor_id TEXT NOT NULL, target_id TEXT NOT NULL, action TEXT NOT NULL,
        previous TEXT NOT NULL, new TEXT NOT NULL)""",
    """CREATE TRIGGER IF NOT EXISTS web_account_audit_no_update_v2 BEFORE UPDATE ON web_account_audit_v2
        BEGIN SELECT RAISE(ABORT,'account audit is append-only'); END""",
    """CREATE TRIGGER IF NOT EXISTS web_account_audit_no_delete_v2 BEFORE DELETE ON web_account_audit_v2
        BEGIN SELECT RAISE(ABORT,'account audit is append-only'); END""",
)
OWNER_USERNAME = "arena"
V2_MIN_PASSWORD = 16  # the same minimum as hash_password()
V2_MAX_ACCOUNTS = 100
_ACCOUNT_ID = re.compile(r"[a-f0-9]{32}\Z")


class AccountRefused(ValueError):
    """Closed reason code for a refused account change; never carries input."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def _boottime_ns():
    # No time.monotonic fallback: suspend must count against the TTL.
    return time.clock_gettime_ns(time.CLOCK_BOOTTIME)


class ArenaAuthV2:
    """Explicit, dormant core; caller supplies the existing coordinator lock.

    No HTTP handler calls this class yet. Schema/bootstrap are deliberate
    operations, never performed from a read or a failed login. The fixture
    initializer is NOT a production migration or a restore procedure.
    """

    def __init__(self, database, coordinator_lock, *, origin, clock_ns=None):
        # Lazy import keeps the unchanged V1 entry point independent of POSIX flock.
        from remote_worker_coordinator_lock import CoordinatorLock
        self._lock_type = CoordinatorLock
        self._path = Path(database).resolve(strict=True)
        self._guard = coordinator_lock
        self._pid = os.getpid()
        self._file = self._identity(self._path)
        self._fd = getattr(coordinator_lock, "_fd", None)
        self._ownership_token = getattr(coordinator_lock, "ownership_token", None)
        self._guard_file = self._identity(str(self._path) + ".coordinator.lock")
        self._clock = _boottime_ns if clock_ns is None else clock_ns
        self._mutex = threading.RLock()
        self._last = -1
        self._fault = False
        self._epoch = None
        self._attempts = {}
        parsed = urlsplit(origin)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username
                or parsed.password or parsed.path or parsed.query or parsed.fragment
                or origin != f"https://{parsed.netloc}"):
            raise V2Unavailable("Invalid V2 origin")
        self._origin = origin
        self._check_guard()

    @staticmethod
    def _identity(path):
        st = os.stat(path)
        return st.st_dev, st.st_ino

    def _check_guard(self):
        try:
            if (self._fault or os.getpid() != self._pid
                    or type(self._guard) is not self._lock_type
                    or self._ownership_token is None or self._guard.ownership_token is not self._ownership_token
                    or self._fd is None or self._guard._fd != self._fd
                    or Path(self._guard.path).resolve() != Path(str(self._path) + ".coordinator.lock")
                    or self._identity(self._path) != self._file
                    or self._identity(self._guard.path) != self._guard_file):
                raise V2Unavailable("V2 coordinator unavailable")
            st = os.fstat(self._fd)
            if (st.st_dev, st.st_ino) != self._guard_file:
                raise V2Unavailable("V2 coordinator unavailable")
        except (OSError, V2Unavailable):
            self._fault = True
            raise V2Unavailable("V2 coordinator unavailable") from None

    def _now(self):
        self._check_guard()
        try:
            value = self._clock()
            if type(value) is not int or not self._last <= value < 2**63 - _V2_TTL_NS or value < 0:
                raise ValueError
        except Exception:
            self._fault = True
            raise V2Unavailable("V2 clock unavailable") from None
        self._last = value
        return value

    @contextmanager
    def _db(self, write=False):
        self._check_guard()
        mode = "rw" if write else "ro"
        with closing(sqlite3.connect(self._path.as_uri() + "?mode=" + mode, uri=True, timeout=5)) as db:
            db.execute("PRAGMA foreign_keys=ON")
            if write:
                db.execute("BEGIN IMMEDIATE")
            else:
                db.execute("PRAGMA query_only=ON")
                db.execute("BEGIN")
            try:
                yield db
                self._check_guard()
                if write:
                    try:
                        db.commit()
                    except sqlite3.Error:
                        self._fault = True
                        raise
            except BaseException:
                db.rollback()
                raise

    def initialize_empty_fixture(self, username, legacy_password_hash):
        """One-time bootstrap of fresh fixture only; preserve exact hash."""
        if username != "arena" or _v2_password_parts(legacy_password_hash) is None:
            raise V2Unavailable("Invalid bootstrap identity")
        with self._mutex, self._db(write=True) as db:
            # Refuse existing DB schema, including an Arena production DB.
            if db.execute("SELECT 1 FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' LIMIT 1").fetchone():
                raise V2Unavailable("Fixture must be empty")
            for sql in _V2_DDL:
                db.execute(sql)
            account_id = secrets.token_hex(16)
            db.execute("INSERT INTO web_accounts_v2 VALUES (?, ?, ?, 'ADMIN', 1, 0)",
                       (account_id, username, legacy_password_hash))
            db.execute("INSERT INTO web_epoch_v2 VALUES (1, '')")
            return account_id

    def install_schema(self, legacy_password_hash):
        """Explicit one-time install of V2 tables into an EXISTING database.

        For the offline installer only (never called by the server): refuses
        when any V2 object already exists, installs the schema and the
        ``arena`` Admin with the EXACT supplied hash in one transaction, and
        touches no other table. Sessions need a later start_epoch().
        """
        if _v2_password_parts(legacy_password_hash) is None:
            raise V2Unavailable("Invalid bootstrap identity")
        with self._mutex, self._db(write=True) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name LIKE '%\\_v2' ESCAPE '\\' LIMIT 1").fetchone():
                raise V2Unavailable("V2 already installed")
            for sql in _V2_DDL:
                db.execute(sql)
            account_id = secrets.token_hex(16)
            db.execute("INSERT INTO web_accounts_v2 VALUES (?, 'arena', ?, 'ADMIN', 1, 0)",
                       (account_id, legacy_password_hash))
            db.execute("INSERT INTO web_epoch_v2 VALUES (1, '')")
            return account_id

    def start_epoch(self):
        """New process-bound epoch, never restored from SQLite."""
        with self._mutex:
            if self._epoch is not None:
                raise V2Unavailable("V2 epoch already started")
            epoch = secrets.token_hex(32)
            with self._db(write=True) as db:
                self._now()
                arena = db.execute("SELECT role,active,password_hash FROM web_accounts_v2 WHERE username='arena'").fetchone()
                if not arena or arena[:2] != ("ADMIN", 1) or not _v2_password_parts(arena[2]):
                    raise V2Unavailable("Bootstrap unavailable")
                if db.execute("UPDATE web_epoch_v2 SET epoch=? WHERE singleton=1", (epoch,)).rowcount != 1:
                    raise V2Unavailable("Epoch unavailable")
                # A session of an earlier epoch can never be valid again. Without
                # this the 4096-row limit would one day refuse every login.
                db.execute("DELETE FROM web_sessions_v2")
            self._epoch = epoch

    def _check_epoch(self, db):
        if self._epoch is None or db.execute("SELECT epoch FROM web_epoch_v2 WHERE singleton=1").fetchone() != (self._epoch,):
            raise V2Unavailable("V2 epoch unavailable")

    def _reserve_attempt(self, username, peer, now):
        # Bound all attempts, not just failures; no eviction of active buckets.
        window = LOGIN_WINDOW_SECONDS * 1_000_000_000
        self._attempts = {k: v for k, v in self._attempts.items() if now - v[0] < window}
        keys = (("peer", peer), ("account", username), ("global", "all"))
        limits = (LOGIN_MAX_FAILURES, LOGIN_MAX_FAILURES, 100)
        if len(self._attempts) + sum(k not in self._attempts for k in keys) > 4096:
            return False
        for key, limit in zip(keys, limits):
            if self._attempts.get(key, (now, 0))[1] >= limit:
                return False
        for key in keys:
            start, count = self._attempts.get(key, (now, 0))
            self._attempts[key] = (start, count + 1)
        return True

    @staticmethod
    def _account(db, username):
        return db.execute("""SELECT account_id,username,password_hash,role,active,generation
                             FROM web_accounts_v2 WHERE username=?""", (username,)).fetchone()

    def login(self, username, password, peer, origin):
        """Return one-time credentials, or None on any denial."""
        if (origin != self._origin or not isinstance(username, str) or not _LOGIN_V2.fullmatch(username)
                or not isinstance(password, str) or not 1 <= len(password) <= 1024
                or not isinstance(peer, str) or not 1 <= len(peer) <= 128):
            return None
        try:
            # Password verification outside the SQLite writer reservation.
            with self._mutex:
                now = self._now()
                if not self._reserve_attempt(username, peer, now):
                    return None
                with self._db() as db:
                    self._check_epoch(db)
                    found = self._account(db, username)
            parts = _v2_password_parts(found[2]) if found else None
            n, salt, expected = parts or (PBKDF2_ITERATIONS, bytes(16), bytes(32))
            actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, n)
            valid = hmac.compare_digest(actual, expected)
            if not valid or not parts or not found or found[4] != 1:
                return None
            WebRole(found[3])
            if not isinstance(found[0], str) or not re.fullmatch(r"[a-f0-9]{32}", found[0]):
                return None
            token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            with self._mutex, self._db(write=True) as db:
                self._check_epoch(db)
                now = self._now()
                if self._account(db, username) != found:
                    return None
                # Expired sessions are already refused; only their rows go away.
                db.execute("DELETE FROM web_sessions_v2 WHERE expires_ns<=?", (now,))
                if db.execute("SELECT count(*) FROM web_sessions_v2").fetchone()[0] >= 4096:
                    return None
                db.execute("INSERT INTO web_sessions_v2 VALUES (?,?,?,?,?,?,?,0)",
                           (_v2_digest(token), _v2_digest(csrf), found[0], found[5],
                            self._epoch, now, now + _V2_TTL_NS))
            return V2Credentials(token, csrf)
        except (OSError, sqlite3.Error, ValueError, V2Unavailable):
            return None

    def _lookup(self, db, header, now):
        digest = _v2_digest(_v2_cookie_token(header))
        if digest is None:
            return None
        self._check_epoch(db)
        row = db.execute("""SELECT a.account_id,a.username,a.role,a.generation,s.csrf_digest,s.issued_ns,s.expires_ns
            FROM web_sessions_v2 s JOIN web_accounts_v2 a ON a.account_id=s.account_id
            WHERE s.digest=? AND s.epoch=? AND s.revoked=0 AND a.active=1
            AND a.generation=s.generation AND s.issued_ns<=? AND s.expires_ns>?
            AND s.expires_ns=s.issued_ns+?""", (digest, self._epoch, now, now, _V2_TTL_NS)).fetchone()
        if row is None:
            return None
        if (not isinstance(row[0], str) or not re.fullmatch(r"[a-f0-9]{32}", row[0])
                or not isinstance(row[1], str) or not _LOGIN_V2.fullmatch(row[1])
                or type(row[3]) is not int or row[3] < 0):
            return None
        return WebPrincipal(row[0], row[1], WebRole(row[2]), row[3]), row[4], row[5], row[6]

    def principal(self, header):
        try:
            with self._mutex:
                with self._db() as db:
                    found = self._lookup(db, header, self._now())
                    if found is None:
                        return None
                    fresh = self._lookup(db, header, self._now())
                    if fresh is None:
                        return None
                # Check the same session's absolute deadline AFTER the final
                # SQLite read and connection close, without another query.
                # _now also latches a regressed/unavailable clock.
                final_now = self._now()
                return fresh[0] if fresh[2] <= final_now < fresh[3] else None
        except (OSError, sqlite3.Error, ValueError, V2Unavailable):
            return None

    def authorize(self, header, minimum_role):
        # Only the caller's fixed route policy supplies minimum_role.
        if type(minimum_role) is not WebRole:
            return None
        principal = self.principal(header)
        rank = {WebRole.VIEWER: 0, WebRole.OPERATOR: 1, WebRole.ADMIN: 2}
        return principal if principal and rank[principal.role] >= rank[minimum_role] else None

    def authorize_mutation(self, header, csrf, origin, minimum_role):
        """Principal for a state-changing request, or None on any denial.

        Requires the exact configured Origin, a CSRF token matching the
        session's digest and a role meeting the caller's fixed route policy.
        """
        if type(minimum_role) is not WebRole or origin != self._origin or _v2_digest(csrf) is None:
            return None
        try:
            with self._mutex:
                with self._db() as db:
                    found = self._lookup(db, header, self._now())
                if found is None or not hmac.compare_digest(found[1], _v2_digest(csrf)):
                    return None
                final_now = self._now()
                if not found[2] <= final_now < found[3]:
                    return None
        except (OSError, sqlite3.Error, ValueError, V2Unavailable):
            return None
        rank = {WebRole.VIEWER: 0, WebRole.OPERATOR: 1, WebRole.ADMIN: 2}
        return found[0] if rank[found[0].role] >= rank[minimum_role] else None

    def step_up(self, header, csrf, origin, password, peer, minimum_role):
        """Principal for a mutation that re-proves the CURRENT account password.

        Same Origin/CSRF/role contract as authorize_mutation, plus a fresh
        password check against the session's own account (never a name or
        role taken from the request). All attempts are rate limited in
        buckets separate from login, the check runs outside the SQLite
        writer, and session/account state is revalidated afterwards.
        Any denial returns None; the password is never stored or logged.
        """
        if (not isinstance(password, str) or not 1 <= len(password) <= 1024
                or not isinstance(peer, str) or not 1 <= len(peer) <= 120):
            return None
        first = self.authorize_mutation(header, csrf, origin, minimum_role)
        if first is None:
            return None
        try:
            with self._mutex:
                if not self._reserve_attempt("stepup:" + first.username, "stepup:" + peer, self._now()):
                    return None
                with self._db() as db:
                    self._check_epoch(db)
                    found = self._account(db, first.username)
            parts = _v2_password_parts(found[2]) if found else None
            n, salt, expected = parts or (PBKDF2_ITERATIONS, bytes(16), bytes(32))
            actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, n)
            valid = hmac.compare_digest(actual, expected)
            if (not valid or not parts or found[0] != first.account_id or found[4] != 1
                    or found[5] != first.generation):
                return None
        except (OSError, sqlite3.Error, ValueError, UnicodeError, V2Unavailable):
            return None
        second = self.authorize_mutation(header, csrf, origin, minimum_role)
        return second if second == first else None

    def list_accounts(self):
        """Accounts and the latest changes, without hashes or session data.

        The caller has already passed the ADMIN gate. Raises V2Unavailable or
        sqlite3.Error when the state cannot be read.
        """
        with self._mutex, self._db() as db:
            self._check_epoch(db)
            now = self._now()
            accounts = [
                {"account_id": row[0], "username": row[1], "role": row[2], "active": bool(row[3]),
                 "generation": row[4], "sessions": row[5], "protected": row[1] == OWNER_USERNAME}
                for row in db.execute("""SELECT a.account_id,a.username,a.role,a.active,a.generation,
                    (SELECT count(*) FROM web_sessions_v2 s WHERE s.account_id=a.account_id
                     AND s.generation=a.generation AND s.epoch=? AND s.revoked=0 AND s.expires_ns>?)
                    FROM web_accounts_v2 a ORDER BY a.username!='arena',a.username""", (self._epoch, now))]
            events = []
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='web_account_audit_v2'").fetchone():
                names = {account["account_id"]: account["username"] for account in accounts}
                events = [
                    {"at": row[0], "actor": names.get(row[1]), "target": names.get(row[2]),
                     "action": row[3], "previous": row[4], "new": row[5]}
                    for row in db.execute("""SELECT at,actor_id,target_id,action,previous,new
                        FROM web_account_audit_v2 ORDER BY id DESC LIMIT 50""")]
        return {"accounts": accounts, "events": events}

    def change_account(self, principal, header, action, *, account_id=None, generation=None,
                       username=None, role=None, active=None, password=None):
        """One audited account change by an Admin who has just passed step_up.

        The Admin's session, role and generation are read again under the same
        write lock as the change, so a concurrently revoked Admin cannot finish
        it. ``generation`` is compare-and-swap: a stale form changes nothing.
        Every change except creation bumps the generation, which ends all
        sessions of that account. The ``arena`` account cannot be changed here.
        """
        new_hash = None
        if action in ("create", "password"):
            if not isinstance(password, str) or not V2_MIN_PASSWORD <= len(password) <= 1024:
                raise AccountRefused("weak_password")
            # Slow on purpose, so outside the SQLite writer reservation.
            try:
                new_hash = hash_password(password)
            except UnicodeError:
                raise AccountRefused("weak_password") from None
        if action == "create" and (not isinstance(username, str) or not _LOGIN_V2.fullmatch(username)):
            raise AccountRefused("invalid")
        if action in ("create", "role") and type(role) is not WebRole:
            raise AccountRefused("invalid")
        if action == "status" and type(active) is not bool:
            raise AccountRefused("invalid")
        if action not in ("create", "role", "status", "password", "revoke"):
            raise AccountRefused("invalid")
        if action != "create" and (not isinstance(account_id, str) or not _ACCOUNT_ID.fullmatch(account_id)
                                   or type(generation) is not int or not 0 <= generation < 2**63 - 2):
            raise AccountRefused("invalid")
        with self._mutex, self._db(write=True) as db:
            actor = self._lookup(db, header, self._now())
            if actor is None or actor[0] != principal or actor[0].role is not WebRole.ADMIN:
                raise AccountRefused("unauthorized")
            if action == "create":
                if db.execute("SELECT 1 FROM web_accounts_v2 WHERE username=?", (username,)).fetchone():
                    raise AccountRefused("exists")
                if db.execute("SELECT count(*) FROM web_accounts_v2").fetchone()[0] >= V2_MAX_ACCOUNTS:
                    raise AccountRefused("limit")
                account_id, generation = secrets.token_hex(16), 0
                db.execute("INSERT INTO web_accounts_v2 VALUES (?,?,?,?,1,0)",
                           (account_id, username, new_hash, role.value))
                previous, new = "", role.value
            else:
                row = db.execute("""SELECT username,role,active,generation FROM web_accounts_v2
                                    WHERE account_id=?""", (account_id,)).fetchone()
                if row is None:
                    raise AccountRefused("not_found")
                if row[0] == OWNER_USERNAME:
                    raise AccountRefused("protected")
                if row[3] != generation:
                    raise AccountRefused("conflict")
                username, generation = row[0], generation + 1
                previous = new = ""
                if action == "role":
                    if row[1] == role.value:
                        raise AccountRefused("unchanged")
                    previous, new = row[1], role.value
                    db.execute("UPDATE web_accounts_v2 SET role=?,generation=? WHERE account_id=?",
                               (role.value, generation, account_id))
                elif action == "status":
                    if bool(row[2]) == active:
                        raise AccountRefused("unchanged")
                    previous, new = (("active", "disabled") if row[2] else ("disabled", "active"))
                    db.execute("UPDATE web_accounts_v2 SET active=?,generation=? WHERE account_id=?",
                               (int(active), generation, account_id))
                elif action == "password":
                    db.execute("UPDATE web_accounts_v2 SET password_hash=?,generation=? WHERE account_id=?",
                               (new_hash, generation, account_id))
                else:
                    db.execute("UPDATE web_accounts_v2 SET generation=? WHERE account_id=?",
                               (generation, account_id))
                db.execute("UPDATE web_sessions_v2 SET revoked=1 WHERE account_id=?", (account_id,))
            for sql in _V2_AUDIT_DDL:
                db.execute(sql)
            db.execute("""INSERT INTO web_account_audit_v2(at,actor_id,target_id,action,previous,new)
                          VALUES(?,?,?,?,?,?)""",
                       (int(time.time()), principal.account_id, account_id, action, previous, new))
        return {"account_id": account_id, "username": username, "generation": generation}

    def same_origin(self, origin):
        return origin == self._origin

    def logout(self, header, origin):
        """Revoke the cookie's session. No CSRF token (#907): a browser that lost
        it could otherwise never sign out. The exact Origin is still required,
        so another site cannot sign the user out."""
        if origin != self._origin:
            return False
        try:
            with self._mutex, self._db(write=True) as db:
                if self._lookup(db, header, self._now()) is None:
                    return False
                return db.execute("UPDATE web_sessions_v2 SET revoked=1 WHERE digest=? AND revoked=0",
                                  (_v2_digest(_v2_cookie_token(header)),)).rowcount == 1
        except (OSError, sqlite3.Error, ValueError, V2Unavailable):
            return False

if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--generate-env":
        generate_env_file(sys.argv[2])
    else:
        raise SystemExit("Użycie: python arena_auth.py --generate-env /etc/ai-chess-arena/auth.env")
