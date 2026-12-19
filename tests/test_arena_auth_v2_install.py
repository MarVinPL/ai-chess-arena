"""Offline V2 installer: dry-run default, exact hash, untouched data, refusals. Synthetic DB only."""
import sqlite3

import pytest

import arena_auth as auth
import arena_auth_v2_install as installer
from remote_worker_coordinator_lock import CoordinatorLock

ORIGIN = "https://arena.example"
PASSWORD = "example-test-only-password"


@pytest.fixture
def env():
    return {"ARENA_AUTH_USERNAME": "arena", "ARENA_AUTH_ORIGIN": ORIGIN,
            "ARENA_AUTH_PASSWORD_HASH": auth.hash_password(PASSWORD, salt=b"test-only-salt!!")}


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "copy.sqlite3"
    with sqlite3.connect(path) as c:
        c.execute("CREATE TABLE games(id INTEGER PRIMARY KEY, pgn TEXT)")
        c.execute("INSERT INTO games VALUES (1, '1. e4')")
    return path


def tables(path):
    with sqlite3.connect(path) as c:
        return sorted(r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'"))


def test_dry_run_is_default_and_changes_nothing(db, env):
    before = db.read_bytes()
    assert installer.run(db, False, env).startswith("dry-run ok")
    assert db.read_bytes() == before


def test_apply_installs_exact_hash_and_login_works(db, env):
    assert installer.run(db, True, env) == "installed"
    assert tables(db) == ["games", "web_accounts_v2", "web_epoch_v2", "web_sessions_v2"]
    with sqlite3.connect(db) as c:
        assert c.execute("SELECT pgn FROM games").fetchall() == [("1. e4",)]
        row = c.execute("SELECT username, role, active, generation, password_hash FROM web_accounts_v2").fetchone()
    assert row == ("arena", "ADMIN", 1, 0, env["ARENA_AUTH_PASSWORD_HASH"])
    with CoordinatorLock(db) as lock:
        v2 = auth.ArenaAuthV2(db, lock, origin=ORIGIN)
        v2.start_epoch()
        creds = v2.login("arena", PASSWORD, "127.0.0.1", ORIGIN)
        assert creds is not None
        header = auth.v2_session_cookie(creds.token).split(";", 1)[0]
        assert v2.principal(header).role is auth.WebRole.ADMIN
        assert v2.login("arena", "wrong-password-xx", "127.0.0.1", ORIGIN) is None


def test_second_apply_refused(db, env):
    assert installer.run(db, True, env) == "installed"
    assert installer.run(db, True, env).startswith("refuse: V2 objects already exist")
    assert installer.run(db, False, env).startswith("refuse: V2 objects already exist")


@pytest.mark.parametrize("patch,message", [
    ({"ARENA_AUTH_USERNAME": "admin"}, "ARENA_AUTH_USERNAME"),
    ({"ARENA_AUTH_PASSWORD_HASH": "pbkdf2_sha256$1000$AAAA$BBBB"}, "not accepted"),
    ({"ARENA_AUTH_PASSWORD_HASH": ""}, "not accepted"),
])
def test_refusals_leave_database_untouched(db, env, patch, message):
    before = db.read_bytes()
    result = installer.run(db, True, {**env, **patch})
    assert result.startswith("refuse") and message in result
    assert db.read_bytes() == before


def test_missing_db_refused(tmp_path, env):
    assert installer.run(tmp_path / "nope.sqlite3", True, env).startswith("refuse: database file")


def test_bad_origin_refused_without_changes(db, env):
    before = tables(db)
    assert installer.run(db, True, {**env, "ARENA_AUTH_ORIGIN": "http://insecure"}).startswith("refuse")
    assert tables(db) == before


def test_running_server_holding_lock_blocks_install(db, env):
    with CoordinatorLock(db):
        assert installer.run(db, True, env).startswith("refuse")
    assert tables(db) == ["games"]
