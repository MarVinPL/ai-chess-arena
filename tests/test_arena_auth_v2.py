"""Offline B1.1 fixture; no production DB, HTTP activation or token administration."""
import hashlib
import sqlite3

import pytest

import arena_auth as auth
from remote_worker_coordinator_lock import CoordinatorLock

ORIGIN = "https://arena.example"
PASSWORD = "example-test-only-password"
OTHER = "0123456789abcdef0123456789abcdef"


class Clock:
    def __init__(self):
        self.now = 10_000_000_000

    def __call__(self):
        return self.now


@pytest.fixture(scope="module")
def legacy_hash():
    return auth.hash_password(PASSWORD, salt=b"test-only-salt!!")


@pytest.fixture
def authority(tmp_path, legacy_hash):
    path = tmp_path / "arena.sqlite3"
    path.touch()
    clock = Clock()
    with CoordinatorLock(path) as lock:
        v2 = auth.ArenaAuthV2(path, lock, origin=ORIGIN, clock_ns=clock)
        account = v2.initialize_empty_fixture("arena", legacy_hash)
        v2.start_epoch()
        yield v2, path, lock, clock, account


def login(v2, user="arena", peer="127.0.0.1"):
    result = v2.login(user, PASSWORD, peer, ORIGIN)
    assert result is not None
    return result


def cookie(credential):
    return auth.v2_session_cookie(credential.token).split(";", 1)[0]


def add_account(path, user, role, legacy_hash):
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO web_accounts_v2 VALUES (?, ?, ?, ?, 1, 0)",
                   (OTHER, user, legacy_hash, role))


def test_bootstrap_exact_hash_and_identity(authority, legacy_hash):
    v2, path, _, _, account = authority
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT account_id,username,password_hash,role,active,generation FROM web_accounts_v2").fetchall() == [
            (account, "arena", legacy_hash, "ADMIN", 1, 0)]
    result = login(v2)
    assert v2.principal(cookie(result)) == auth.WebPrincipal(account, "arena", auth.WebRole.ADMIN, 0)
    assert result.token not in repr(result) and result.csrf not in repr(result)
    with pytest.raises(auth.V2Unavailable):
        v2.initialize_empty_fixture("arena", legacy_hash)


@pytest.mark.parametrize("role", list(auth.WebRole))
def test_three_roles(authority, legacy_hash, role):
    v2, path, *_ = authority
    add_account(path, "other", role.value, legacy_hash)
    header = cookie(login(v2, "other"))
    order = list(auth.WebRole)
    for minimum in order:
        assert bool(v2.authorize(header, minimum)) == (order.index(role) >= order.index(minimum))
    assert v2.authorize(header, "ADMIN") is None


def test_digest_only_cookie_csrf_and_readonly(authority):
    v2, path, *_ = authority
    cred = login(v2)
    header = cookie(cred)
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT digest,csrf_digest FROM web_sessions_v2").fetchone() == (
            hashlib.sha256(cred.token.encode()).digest(), hashlib.sha256(cred.csrf.encode()).digest())
    before = path.read_bytes()
    assert v2.principal(header)
    assert path.read_bytes() == before
    for attr in ("HttpOnly", "Secure", "SameSite=Strict", "Path=/", "Max-Age=28800"):
        assert attr in auth.v2_session_cookie(cred.token)
    assert "Domain=" not in auth.v2_session_cookie(cred.token)
    assert not v2.logout(header, cred.csrf, "https://other.example")
    assert not v2.logout(header, cred.token, ORIGIN)
    assert v2.logout(header, cred.csrf, ORIGIN)
    assert not v2.principal(header)
    assert not v2.logout(header, cred.csrf, ORIGIN)


def test_one_session_logout(authority):
    v2, *_ = authority
    one, two = login(v2), login(v2)
    assert v2.logout(cookie(one), one.csrf, ORIGIN)
    assert v2.principal(cookie(two))


def test_expiry_exact_and_suspend_jump(authority):
    v2, _, _, clock, _ = authority
    header = cookie(login(v2))
    clock.now += auth.SESSION_TTL_SECONDS * 1_000_000_000 - 1
    assert v2.principal(header)
    clock.now += 1
    assert v2.principal(header) is None


def test_clock_regression_latches_epoch(authority):
    v2, _, _, clock, _ = authority
    header = cookie(login(v2))
    clock.now += 5
    assert v2.principal(header)
    clock.now -= 1
    assert not v2.principal(header)
    clock.now += 100
    assert not v2.principal(header)
    assert not v2.login("arena", PASSWORD, "new-peer", ORIGIN)


def test_clock_error_latches_epoch(authority):
    v2, _, _, clock, _ = authority
    header = cookie(login(v2))
    clock.now = float("nan")
    assert not v2.principal(header)
    clock.now = 100_000_000_000
    assert not v2.principal(header)


def test_epoch_restart_and_lock_reacquisition(authority):
    v2, path, lock, clock, account = authority
    old = cookie(login(v2))
    lock.close()
    assert not v2.principal(old)
    lock.acquire()
    assert not v2.principal(old)
    new = auth.ArenaAuthV2(path, lock, origin=ORIGIN, clock_ns=clock)
    new.start_epoch()
    assert not new.principal(old)
    assert new.principal(cookie(login(new))).account_id == account


def test_epoch_replaced_invalidates_old_instance(authority):
    v2, path, lock, clock, _ = authority
    old = cookie(login(v2))
    next_v2 = auth.ArenaAuthV2(path, lock, origin=ORIGIN, clock_ns=clock)
    next_v2.start_epoch()
    assert not next_v2.principal(old)
    assert not v2.principal(old)
    assert not v2.login("arena", PASSWORD, "peer", ORIGIN)


def test_legacy_and_duplicate_cookie_denied(authority, monkeypatch, legacy_hash):
    v2, *_ = authority
    monkeypatch.setenv("ARENA_AUTH_USERNAME", "arena")
    monkeypatch.setenv("ARENA_AUTH_PASSWORD_HASH", legacy_hash)
    monkeypatch.setenv("ARENA_AUTH_SESSION_SECRET", auth._b64e(b"x"*48))
    monkeypatch.setenv("ARENA_AUTH_ORIGIN", ORIGIN)
    legacy = auth.session_cookie(auth.create_session_token("arena")).split(";", 1)[0]
    assert auth.session_user(legacy) == "arena"
    header = cookie(login(v2))
    for malformed in (legacy, header + "; " + header, header + "; " + auth.V2_COOKIE_NAME,
                      header + "\r\n", auth.V2_COOKIE_NAME + "=invalid", "worker_token=" + header.split("=")[1]):
        assert not v2.principal(malformed)
    assert auth.session_user(header) is None


@pytest.mark.parametrize("mutation", [
    "role='ADMIN',generation=generation+1",
    "active=0,generation=generation+1",
    "password_hash='changed',generation=generation+1",
    "generation=generation+1",
])
def test_generation_invalidates(authority, legacy_hash, mutation):
    v2, path, *_ = authority
    add_account(path, "other", "VIEWER", legacy_hash)
    old = cookie(login(v2, "other"))
    with sqlite3.connect(path) as db:
        db.execute("UPDATE web_accounts_v2 SET " + mutation + " WHERE username='other'")
    assert not v2.principal(old)


@pytest.mark.parametrize("mutation", [
    "UPDATE web_accounts_v2 SET role='VIEWER',generation=1 WHERE username='arena'",
    "UPDATE web_accounts_v2 SET active=0,generation=1 WHERE username='arena'",
    "DELETE FROM web_accounts_v2 WHERE username='arena'",
    "UPDATE web_accounts_v2 SET password_hash='bad' WHERE username='arena'",
    "UPDATE web_accounts_v2 SET username='alias',generation=1 WHERE username='arena'",
    "UPDATE web_accounts_v2 SET generation=-1 WHERE username='arena'",
])
def test_protected_bootstrap_and_generation(authority, mutation):
    _, path, *_ = authority
    with sqlite3.connect(path) as db, pytest.raises(sqlite3.IntegrityError):
        db.execute(mutation)


def test_password_check_race_revalidates(authority, legacy_hash, monkeypatch):
    v2, path, *_ = authority
    add_account(path, "other", "VIEWER", legacy_hash)
    real = auth.hashlib.pbkdf2_hmac
    def changed(*args):
        result = real(*args)
        with sqlite3.connect(path) as db:
            db.execute("UPDATE web_accounts_v2 SET role='OPERATOR',generation=1 WHERE username='other'")
        return result
    monkeypatch.setattr(auth.hashlib, "pbkdf2_hmac", changed)
    assert not v2.login("other", PASSWORD, "peer", ORIGIN)
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT count(*) FROM web_sessions_v2").fetchone() == (0,)


def test_limit_and_uniform_denial(authority):
    v2, _, _, clock, _ = authority
    assert not v2.login("arena", PASSWORD, "peer", "https://attacker.example")
    assert not v2.login("unknown", PASSWORD, "other-peer", ORIGIN)
    for _ in range(auth.LOGIN_MAX_FAILURES):
        assert not v2.login("arena", "wrong", "peer", ORIGIN)
    assert not v2.login("arena", PASSWORD, "new-peer", ORIGIN)
    clock.now += auth.LOGIN_WINDOW_SECONDS * 1_000_000_000
    assert login(v2)


def test_no_production_schema_migration(tmp_path, legacy_hash):
    path = tmp_path / "existing.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE games(id INTEGER)")
    with CoordinatorLock(path) as lock:
        v2 = auth.ArenaAuthV2(path, lock, origin=ORIGIN, clock_ns=Clock())
        with pytest.raises(auth.V2Unavailable):
            v2.initialize_empty_fixture("arena", legacy_hash)
        with pytest.raises(sqlite3.Error):
            v2.start_epoch()
        assert not v2.login("arena", PASSWORD, "peer", ORIGIN)
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall() == [("games",)]


def test_db_replacement_is_denied(authority):
    v2, path, *_ = authority
    header = cookie(login(v2))
    path.rename(path.with_suffix(".old"))
    path.write_bytes(path.with_suffix(".old").read_bytes())
    assert not v2.principal(header)


def test_real_boottime_fixture(tmp_path, legacy_hash):
    path = tmp_path / "clock.sqlite3"
    path.touch()
    with CoordinatorLock(path) as lock:
        v2 = auth.ArenaAuthV2(path, lock, origin=ORIGIN)
        v2.initialize_empty_fixture("arena", legacy_hash)
        v2.start_epoch()
        assert v2.principal(cookie(login(v2)))


def test_point_of_publication_not_expired(authority, monkeypatch):
    v2, _, _, clock, _ = authority
    header = cookie(login(v2))
    original = v2._lookup
    def advance(db, supplied, now):
        result = original(db, supplied, now)
        clock.now += auth.SESSION_TTL_SECONDS * 1_000_000_000
        return result
    monkeypatch.setattr(v2, "_lookup", advance)
    assert v2.principal(header) is None


def test_unqualified_bootstrap_alias_or_hash(tmp_path):
    path = tmp_path / "empty.sqlite3"
    path.touch()
    with CoordinatorLock(path) as lock:
        v2 = auth.ArenaAuthV2(path, lock, origin=ORIGIN, clock_ns=Clock())
        with pytest.raises(auth.V2Unavailable):
            v2.initialize_empty_fixture("Arena", "invalid")
        with pytest.raises(auth.V2Unavailable):
            v2.initialize_empty_fixture("arena", "invalid")
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT count(*) FROM sqlite_master").fetchone() == (0,)

def test_b12_r1a_expiry_after_final_lookup(authority, monkeypatch):
    v2, _, _, clock, _ = authority
    header = cookie(login(v2))
    original = v2._lookup
    calls = []

    def advance_after_last_lookup(db, supplied, now):
        calls.append(now)
        found = original(db, supplied, now)
        if len(calls) == 2:
            assert found is not None
            clock.now += auth.SESSION_TTL_SECONDS * 1_000_000_000
        return found

    monkeypatch.setattr(v2, "_lookup", advance_after_last_lookup)
    assert v2.principal(header) is None
    assert len(calls) == 2  # no additional lookup for the final time check


def test_b12_r1b_clock_regression_after_final_lookup(authority, monkeypatch):
    v2, _, _, clock, _ = authority
    header = cookie(login(v2))
    original = v2._lookup
    calls = []

    def regress_after_last_lookup(db, supplied, now):
        calls.append(now)
        found = original(db, supplied, now)
        if len(calls) == 2:
            assert found is not None
            clock.now -= 1
        return found

    monkeypatch.setattr(v2, "_lookup", regress_after_last_lookup)
    assert v2.principal(header) is None
    assert len(calls) == 2
    # Recovery of the clock alone must not undo the latched denial.
    clock.now += 2
    assert v2.principal(header) is None
    assert len(calls) == 2
    assert not v2.login("arena", PASSWORD, "new-peer", ORIGIN)
