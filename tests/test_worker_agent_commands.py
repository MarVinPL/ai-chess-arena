"""Claude's switch, and the download/remove commands (stages A and B)."""
from contextlib import closing
import json
import sqlite3

import pytest

import remote_worker_commands as rwc
import remote_worker_resource_reservations as reservations
import server
import worker_command_admin as wca
from remote_worker_tokens import WorkerTokenStore
from scripts import claude_worker_command as cli
from tests.test_arena_auth_v2_http import (  # noqa: F401  (fixtures)
    DISPATCHED, ORIGIN, PASSWORD, call, http, login, raw_status, v2)

W = "phone-worker-01"
SHA = "ab" * 32


class Clock:
    now = 1_800_000_000.0

    def __call__(self):
        return self.now


@pytest.fixture
def env(tmp_path, monkeypatch):
    db, clock = tmp_path / "w.sqlite3", Clock()
    token = WorkerTokenStore(db, clock=clock).issue(W)
    monkeypatch.setattr(reservations, "admitted_native_models", lambda _: [
        {"model_id": 11, "version_id": 3, "name": "m", "sha256": SHA, "size_bytes": 5, "license": "x"}])
    return rwc.WorkerCommands(db, clock=clock), clock, token, db


def latest(env):
    return rwc.read_commands(env[3], clock=env[1])["workers"][0]["commands"][0]


def test_claude_needs_the_panel_switch_and_loses_it(env):
    commands, _, token, _ = env
    commands.poll(W, True, machine_token=token)
    with pytest.raises(rwc.CommandRefused, match="agent_not_allowed"):
        commands.send(W, "start", actor=rwc.AGENT)
    with pytest.raises(ValueError):
        commands.set_agent(W, True, actor=rwc.AGENT)  # it cannot switch itself on
    commands.set_agent(W, True, actor="arena")
    commands.send(W, "start", actor=rwc.AGENT)
    commands.set_agent(W, False, actor="arena")
    assert (latest(env)["actor"], latest(env)["reason"]) == ("claude", "switched_off")
    assert commands.poll(W, True, machine_token=token) == {"state": "none"}


def test_model_commands_need_an_app_that_lists_its_models(env):
    commands, _, token, _ = env
    commands.poll(W, True, machine_token=token)  # stage 1 app
    with pytest.raises(rwc.CommandRefused, match="unsupported"):
        commands.send(W, "remove", actor="arena", sha256=SHA)


def test_download_and_remove_carry_only_closed_identifiers(env):
    commands, clock, token, _ = env
    commands.poll(W, True, machine_token=token, cached=[])
    with pytest.raises(rwc.CommandRefused, match="model"):
        commands.send(W, "download", actor="arena", model_id=99, version_id=1)
    sent = commands.send(W, "download", actor="arena", model_id=11, version_id=3)
    assert commands.poll(W, True, machine_token=token, cached=[]) == {
        "state": "command", "command_id": sent["command_id"], "kind": "download",
        "model_id": 11, "version_id": 3}
    clock.now += rwc.REPORT_SECONDS + 1  # a download is allowed to take longer
    assert latest(env)["state"] == "delivered"
    commands.report(W, sent["command_id"], "refused", "no_wifi", machine_token=token, detail="Brak Wi-Fi")
    assert latest(env)["detail"] == "Brak Wi-Fi"
    commands.send(W, "remove", actor="arena", sha256=SHA)
    assert commands.poll(W, True, machine_token=token, cached=[SHA])["sha256"] == SHA
    assert rwc.read_commands(env[3], clock=env[1])["workers"][0]["models"] == [SHA]


@pytest.mark.parametrize("kwargs", [
    {"sha256": "../etc/passwd"}, {"sha256": SHA.upper()}, {}, {"sha256": SHA, "model_id": 1}])
def test_remove_accepts_only_a_digest(env, kwargs):
    env[0].poll(W, True, machine_token=env[2], cached=[])
    with pytest.raises(ValueError):
        env[0].send(W, "remove", actor="arena", **kwargs)


@pytest.mark.parametrize("cached", [["x"], SHA, [SHA] * (rwc.MAX_CACHED + 1)])
def test_bad_model_list_is_refused(env, cached):
    with pytest.raises(ValueError):
        env[0].poll(W, True, machine_token=env[2], cached=cached)


def test_update_waits_like_a_download_and_may_find_nothing_new(env):
    commands, clock, token, _ = env
    commands.poll(W, True, machine_token=token)
    commands.set_agent(W, True, actor="arena")
    commands.send(W, "update", actor=rwc.AGENT)
    got = commands.poll(W, True, machine_token=token)
    assert got["kind"] == "update" and set(got) == {"state", "command_id", "kind"}
    clock.now += rwc.REPORT_SECONDS + 60
    assert latest(env)["state"] == "delivered"
    commands.report(W, got["command_id"], "refused", "up_to_date", machine_token=token)
    assert latest(env)["reason"] == "up_to_date"


@pytest.mark.parametrize("kinds,extra", [
    (",'download','remove','update','compare','compare_pause','nord_download','nord_remove','monitoring_on','monitoring_off','speed','speed_stop'",
     ",\n    model_id INTEGER, version_id INTEGER, sha256 TEXT, detail TEXT"),
    (",'update','compare','compare_pause','nord_download','nord_remove','monitoring_on','monitoring_off','speed','speed_stop'", ""),
    (",'compare','compare_pause','nord_download','nord_remove','monitoring_on','monitoring_off','speed','speed_stop'", ""),
    (",'nord_download','nord_remove','monitoring_on','monitoring_off','speed','speed_stop'", ""),
    (",'monitoring_on','monitoring_off','speed','speed_stop'", ""),
    (",'speed','speed_stop'", ""),
], ids=["stage-one", "with-model-commands", "with-update", "with-compare", "with-pack", "with-monitoring"])
def test_older_table_is_rebuilt_with_its_history(tmp_path, kinds, extra):
    db = tmp_path / "old.sqlite3"
    with closing(sqlite3.connect(db)) as con, con:
        old = rwc._COMMANDS.replace(",'compare_model'", "").replace(",'open'", "").replace(kinds, "").replace(extra, "")
        assert "'speed_stop'" not in old
        con.execute(old)
        con.execute("INSERT INTO worker_remote_commands (command_id,worker_id,kind,state,actor,created_at,expires_at)"
                    " VALUES ('a',?,'start','done','arena',1,2)", (W,))
    rwc.WorkerCommands(db)
    rwc.WorkerCommands(db)
    with closing(sqlite3.connect(db)) as con:
        assert con.execute("SELECT command_id,kind,sha256 FROM worker_remote_commands").fetchall() == [
            ("a", "start", None)]
        con.execute("INSERT INTO worker_remote_commands (command_id,worker_id,kind,state,actor,created_at,expires_at)"
                    " VALUES ('b',?,'speed','done','arena',1,2)", (W,))
        sql = "SELECT name FROM sqlite_master WHERE name LIKE 'worker_remote_commands%'"
        assert sorted(r[0] for r in con.execute(sql)) == ["worker_remote_commands", "worker_remote_commands_open"]


def test_cli_queues_as_claude_only_when_switched_on(env, capsys):
    commands, _, token, db = env
    real = rwc.WorkerCommands(db)  # the CLI uses the real clock
    commands.poll(W, True, machine_token=token)
    assert cli.main(["--db", str(db), "send", W, "connect"]) == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "agent_not_allowed"
    real.set_agent(W, True, actor="arena")
    assert cli.main(["--db", str(db), "send", W, "connect"]) == 0
    assert rwc.read_commands(db)["workers"][0]["commands"][0]["actor"] == "claude"


def test_admin_switch_route(http, monkeypatch, tmp_path):
    db = tmp_path / "workers.sqlite3"
    token = WorkerTokenStore(db).issue(W)
    rwc.WorkerCommands(db).poll(W, True, machine_token=token)
    monkeypatch.setattr(server, "DB", db)
    monkeypatch.setenv(wca.ENV_SWITCH, "1")
    cookie, csrf, _ = login(http, "arena")

    def post(path, payload, c=cookie, s=csrf):
        return call(http, path, "POST", payload, cookie=c, csrf=s)[0]

    body = {"worker_id": W, "allowed": True}
    assert post(wca.AGENT_PATH, body, s=None) == 403
    for user in ("op", "view"):
        c, s, _ = login(http, user)
        assert post(wca.AGENT_PATH, body, c, s) == 403
    assert post(wca.AGENT_PATH, {**body, "allowed": 1}) == 400
    assert post(wca.AGENT_PATH, body) == 200
    assert rwc.read_commands(db)["workers"][0]["agent"] is True
    for bad in ({"worker_id": W, "kind": "remove"}, {"worker_id": W, "kind": "start", "sha256": SHA},
                {"worker_id": W, "kind": "remove", "sha256": "x"}):
        assert post(wca.SEND_PATH, bad) == 400
