"""Panel -> phone commands: closed list, consent on the phone, one-time delivery."""
import json
import sqlite3

import pytest

import worker_push
import remote_worker_commands as rwc
import server
import worker_command_admin as wca
from remote_worker_tokens import WorkerTokenStore
from tests.test_arena_auth_v2_http import (  # noqa: F401  (fixtures)
    DISPATCHED, ORIGIN, PASSWORD, call, http, login, raw_status, v2)

W, OTHER = "phone-worker-01", "phone-worker-02"


class Clock:
    now = 1_800_000_000.0

    def __call__(self):
        return self.now


@pytest.fixture
def env(tmp_path):
    db, clock = tmp_path / "w.sqlite3", Clock()
    tokens = WorkerTokenStore(db, clock=clock)
    return rwc.WorkerCommands(db, clock=clock), clock, tokens.issue(W), tokens.issue(OTHER), db


def latest(env):
    return rwc.read_commands(env[4], clock=env[1])["workers"][0]["commands"][0]


def test_command_needs_known_phone_and_consent(env):
    commands, _, token, _, _ = env
    with pytest.raises(rwc.CommandRefused, match="unsupported"):
        commands.send(W, "start", actor="arena")
    commands.poll(W, False, machine_token=token)
    with pytest.raises(rwc.CommandRefused, match="not_allowed"):
        commands.send(W, "start", actor="arena")


def test_command_is_delivered_once_and_reported(env):
    commands, _, token, other, _ = env
    commands.poll(W, True, machine_token=token)
    commands.poll(OTHER, True, machine_token=other)
    sent = commands.send(W, "start", actor="arena")
    assert commands.poll(OTHER, True, machine_token=other) == {"state": "none"}
    assert commands.poll(W, True, machine_token=token) == {
        "state": "command", "command_id": sent["command_id"], "kind": "start"}
    assert commands.poll(W, True, machine_token=token) == {"state": "none"}
    with pytest.raises(ValueError):
        commands.report(OTHER, sent["command_id"], "done", None, machine_token=other)
    for _ in range(2):  # a lost reply may be repeated
        assert commands.report(W, sent["command_id"], "refused", "stopped_on_phone",
                               machine_token=token) == {"state": "recorded"}
    with pytest.raises(ValueError):
        commands.report(W, sent["command_id"], "done", None, machine_token=token)
    assert (latest(env)["state"], latest(env)["reason"]) == ("refused", "stopped_on_phone")


def _ordered(env, kind="update"):
    commands, _, token, _, _ = env
    commands.poll(W, True, machine_token=token)
    command_id = commands.send(W, kind, actor="arena")["command_id"]
    commands.poll(W, True, machine_token=token)
    return command_id


def _safety(env):
    from remote_worker_jobs import DurableWorkerJobs
    return DurableWorkerJobs(env[4], clock=env[1]).update_safety_snapshot(W)


@pytest.fixture
def window(monkeypatch):
    monkeypatch.setenv("ARENA_WORKER_UPDATE_WINDOW_ADMIN", "1")


def test_ordered_update_confirms_an_idle_phone_for_the_install(env, window):
    commands, clock, token, _, _ = env
    command_id = _ordered(env)
    assert _safety(env)[0] == "unknown"
    assert commands.report(W, command_id, "done", None, machine_token=token, install=True) == {"state": "recorded"}
    assert _safety(env)[0] == "idle_confirmed"
    clock.now += 31  # the usual short window, nothing longer
    assert _safety(env)[0] == "unknown"
    with pytest.raises(ValueError):  # one order opens one window
        commands.report(W, command_id, "done", None, machine_token=token, install=True)
    assert _safety(env)[0] == "unknown"


def test_ordered_update_never_clears_a_running_job(env, window):
    from remote_worker_jobs import DurableWorkerJobs
    commands, clock, token, _, db = env
    DurableWorkerJobs(db, clock=clock)
    with sqlite3.connect(db) as raw:
        raw.execute("INSERT INTO worker_job_safety VALUES (?,'job_1','running',?,?)", (W, clock.now + 60, clock.now))
    command_id = _ordered(env)
    assert commands.report(W, command_id, "done", None, machine_token=token, install=True) == {"state": "not_idle"}
    assert (latest(env)["state"], latest(env)["reason"]) == ("refused", "failed")
    assert "nierozliczone" in latest(env)["detail"]
    assert _safety(env)[0] == "running"


def test_window_needs_the_server_switch(env, monkeypatch):
    monkeypatch.delenv("ARENA_WORKER_UPDATE_WINDOW_ADMIN", raising=False)
    assert env[0].report(W, _ordered(env), "done", None, machine_token=env[2], install=True) == {"state": "not_idle"}
    assert _safety(env)[0] == "unknown"


def _claude_ordered(env):
    commands, _, token, _, _ = env
    commands.poll(W, True, machine_token=token)
    commands.set_agent(W, True, actor="arena")
    command_id = commands.send(W, "update", actor=rwc.AGENT)["command_id"]
    commands.poll(W, True, machine_token=token)
    return command_id


def test_claude_order_opens_the_install_window(env, window):
    commands, _, token, _, _ = env
    command_id = _claude_ordered(env)
    assert commands.report(W, command_id, "done", None, machine_token=token, install=True) == {"state": "recorded"}
    assert _safety(env)[0] == "idle_confirmed"


def test_switching_claude_off_takes_the_order_back(env, window):
    commands, _, token, _, _ = env
    command_id = _claude_ordered(env)
    commands.set_agent(W, False, actor="arena")
    with pytest.raises(ValueError):
        commands.report(W, command_id, "done", None, machine_token=token, install=True)
    assert _safety(env)[0] == "unknown"


@pytest.mark.parametrize("kind,outcome,reason,install", [
    ("start", "done", None, True), ("update", "refused", "busy", True), ("update", "done", None, 1)])
def test_install_window_belongs_only_to_a_finished_update(env, window, kind, outcome, reason, install):
    command_id = _ordered(env, kind)
    with pytest.raises(ValueError):
        env[0].report(W, command_id, outcome, reason, machine_token=env[2], install=install)
    assert _safety(env)[0] == "unknown"


def test_plain_update_report_opens_no_window(env, window):  # the test app and older apps
    env[0].report(W, _ordered(env), "done", None, machine_token=env[2])
    assert _safety(env)[0] == "unknown"


def test_old_command_is_never_delivered(env):
    commands, clock, token, _, _ = env
    commands.poll(W, True, machine_token=token)
    commands.send(W, "start", actor="arena")
    clock.now += rwc.TTL_SECONDS
    assert latest(env)["state"] == "expired"
    assert commands.poll(W, True, machine_token=token) == {"state": "none"}
    commands.send(W, "connect", actor="arena")


def test_unreported_command_expires_and_unblocks(env):
    commands, clock, token, _, _ = env
    commands.poll(W, True, machine_token=token)
    sent = commands.send(W, "connect", actor="arena")
    commands.poll(W, True, machine_token=token)
    with pytest.raises(rwc.CommandRefused, match="pending"):
        commands.send(W, "start", actor="arena")
    clock.now += rwc.REPORT_SECONDS
    commands.send(W, "start", actor="arena")
    with pytest.raises(ValueError):
        commands.report(W, sent["command_id"], "done", None, machine_token=token)


def test_stop_replaces_waiting_start(env):
    commands, _, token, _, _ = env
    commands.poll(W, True, machine_token=token)
    commands.send(W, "start", actor="arena")
    commands.send(W, "stop", actor="arena")
    assert commands.poll(W, True, machine_token=token)["kind"] == "stop"
    assert commands.poll(W, True, machine_token=token) == {"state": "none"}


def test_switching_off_cancels_waiting_command(env):
    commands, _, token, _, _ = env
    commands.poll(W, True, machine_token=token)
    commands.send(W, "start", actor="arena")
    assert commands.poll(W, False, machine_token=token) == {"state": "none"}
    assert latest(env)["reason"] == "switched_off"
    assert commands.poll(W, True, machine_token=token) == {"state": "none"}


@pytest.mark.parametrize("allowed", [1, "true", None])
def test_flag_must_be_boolean(env, allowed):
    with pytest.raises(ValueError):
        env[0].poll(W, allowed, machine_token=env[2])


def test_wrong_token_stores_nothing(env):
    with pytest.raises(PermissionError):
        env[0].poll(W, True, machine_token=env[3])
    assert rwc.read_commands(env[4], clock=env[1])["workers"] == []


def test_read_works_before_first_use(tmp_path):
    assert rwc.read_commands(tmp_path / "empty.sqlite3")["workers"] == []


def test_admin_route(http, monkeypatch, tmp_path):
    db = tmp_path / "workers.sqlite3"
    token = WorkerTokenStore(db).issue(W)
    rwc.WorkerCommands(db).poll(W, True, machine_token=token)
    monkeypatch.setattr(server, "DB", db)
    body = {"worker_id": W, "kind": "start"}
    cookie, csrf, _ = login(http, "arena")

    def send(payload, **kw):
        status, raw, _ = call(http, wca.SEND_PATH, "POST", payload, **{"cookie": cookie, "csrf": csrf, **kw})
        return status, json.loads(raw)

    monkeypatch.delenv(wca.ENV_SWITCH, raising=False)
    assert send(body) == (503, {"error": "disabled", "reason_code": "disabled"})
    monkeypatch.setenv(wca.ENV_SWITCH, "1")
    assert send(body, csrf=None)[0] == 403
    for bad in ({**body, "kind": "reboot"}, {**body, "kind": ["start"]}, {**body, "url": "x"}, {"worker_id": W}):
        assert send(bad)[0] == 400
    for user in ("op", "view"):
        c, s, _ = login(http, user)
        assert send(body, cookie=c, csrf=s)[0] == 403
    assert send(body)[0] == 200
    assert send(body) == (409, {"error": "pending", "reason_code": "pending"})
    listed = rwc.read_commands(db)
    assert listed["workers"][0]["listening"] is True and listed["workers"][0]["commands"][0]["actor"] == "arena"
    assert token not in json.dumps(listed)


def test_compare_pause_takes_back_a_waiting_comparison_only(env):
    commands, _, token, _, _ = env
    commands.poll(W, True, machine_token=token)
    commands.send(W, "compare", actor="arena")
    commands.send(W, "compare_pause", actor="arena")
    assert commands.poll(W, True, machine_token=token)["kind"] == "compare_pause"
    with pytest.raises(rwc.CommandRefused, match="pending"):
        commands.send(W, "compare_pause", actor="arena")
    commands.send(W, "stop", actor="arena")
    commands.poll(W, True, machine_token=token)
    with pytest.raises(rwc.CommandRefused, match="pending"):
        commands.send(W, "compare_pause", actor="arena")


@pytest.mark.parametrize("kind", ["nord_download", "nord_remove", "monitoring_on", "monitoring_off",
                                  "speed", "speed_stop"])
def test_plain_command_carries_no_identity(env, kind):
    commands, _, token, _, _ = env
    commands.poll(W, True, machine_token=token)
    with pytest.raises(ValueError):
        commands.send(W, kind, actor="arena", sha256="0" * 64)
    commands.send(W, kind, actor="arena")
    assert commands.poll(W, True, machine_token=token)["kind"] == kind


def test_speed_stop_takes_back_a_waiting_measurement(env):
    commands, _, token, _, _ = env
    commands.poll(W, True, machine_token=token)
    commands.send(W, "speed", actor="arena")
    commands.send(W, "speed_stop", actor="arena")
    assert commands.poll(W, True, machine_token=token)["kind"] == "speed_stop"


def test_speed_report_is_shown_until_the_switch_goes_off(env):
    commands, clock, token, _, db = env
    run = ["abababab", 1_800_000_000, "completed", 3, 6789.0, 41.3, 9.5, None]
    commands.poll(W, True, machine_token=token, speed={"live": 1, "run": run})
    seen = rwc.read_commands(db, clock=clock)["workers"][0]["speed"]
    assert seen["live"] == 1 and seen["seen_at"] == clock.now
    assert (seen["run"]["move_ms"], seen["run"]["decode_tps"], seen["run"]["load_ms"]) == (6789.0, 9.5, None)
    commands.poll(W, True, machine_token=token)  # an older app keeps the last report
    assert rwc.read_commands(db, clock=clock)["workers"][0]["speed"]["run"]["repeats"] == 3
    commands.poll(W, False, machine_token=token)
    assert rwc.read_commands(db, clock=clock)["workers"][0]["speed"] is None


def test_failed_speed_measurement_shows_its_reason_until_the_next_one(env):
    commands, clock, token, _, db = env
    commands.poll(W, True, machine_token=token, speed={"live": None, "run": None, "error": "Za mało\nbaterii"})
    assert rwc.read_commands(db, clock=clock)["workers"][0]["speed"]["error"] == "Za mało baterii"
    commands.poll(W, True, machine_token=token, speed={"live": 0, "run": None})
    assert "error" not in rwc.read_commands(db, clock=clock)["workers"][0]["speed"]


@pytest.mark.parametrize("report", [
    [], {}, {"live": None}, {"live": -1, "run": None}, {"live": "1", "run": None},
    {"live": None, "run": ["abababab"]},
    {"live": None, "run": ["free text", 1, "completed", 1, 1, 1, 1, 1]},
    {"live": None, "run": ["abababab", 1, "other", 1, 1, 1, 1, 1]},
    {"live": None, "run": ["abababab", 1, "completed", 1, "1", 1, 1, 1]},
    {"live": None, "run": None, "error": None}, {"live": None, "run": None, "error": ""},
    {"live": None, "run": None, "error": "x" * 201}, {"live": None, "run": None, "other": "x"},
])
def test_speed_report_is_checked(env, report):
    commands, _, token, _, _ = env
    with pytest.raises(ValueError, match="speed"):
        commands.poll(W, True, machine_token=token, speed=report)


def test_llama_cpp_switch_is_shown_as_last_reported(env):
    commands, clock, token, _, db = env
    seen = lambda: rwc.read_commands(db, clock=clock)["workers"][0]["llama_enabled"]
    for value in (False, True, None):  # None: an app that does not send it
        commands.poll(W, True, machine_token=token, llama_enabled=value)
        assert seen() is value
    commands.poll(W, True, machine_token=token, llama_enabled=False)
    commands.poll(W, False, machine_token=token, llama_enabled=False)
    assert seen() is None
    for bad in (0, "off", []):
        with pytest.raises(ValueError, match="engine"):
            commands.poll(W, True, machine_token=token, llama_enabled=bad)


def test_comparison_report_is_kept_until_the_switch_goes_off(env):
    commands, clock, token, _, db = env
    name = "llama-0123456789abcdef"
    report = {"runs": [[name, 12, 200, 11, 4, 2, 87.5, 210.0, 3.2], ["nord-r13"]], "live": [name, 12]}
    commands.poll(W, True, machine_token=token, comparison=report)
    seen = rwc.read_commands(db, clock=clock)["workers"][0]["comparison"]
    assert seen["runs"][0] == {"name": name, "done": 12, "total": 200, "accepted": 11, "good": 4,
                               "blunders": 2, "mean_loss": 87.5, "random_loss": 210.0, "median_seconds": 3.2}
    assert seen["runs"][1] == {"name": "nord-r13"}
    assert seen["live"] == {"name": name, "done": 12} and seen["seen_at"] == clock.now
    # A poll without the report (too large to send) keeps the last one.
    commands.poll(W, True, machine_token=token)
    assert rwc.read_commands(db, clock=clock)["workers"][0]["comparison"]["runs"]
    commands.poll(W, False, machine_token=token)
    assert rwc.read_commands(db, clock=clock)["workers"][0]["comparison"] is None


@pytest.mark.parametrize("report", [
    [], {}, {"runs": [], "live": None, "moves": []}, {"runs": [["a"]] * 7, "live": None},
    {"runs": [["free text with spaces"]], "live": None},
    {"runs": [["a", 1, 200, 1, 1, 0, "1", 1, 1]], "live": None},
    {"runs": [["a", None, 200, 1, 1, 0, 1, 1, 1]], "live": None},
    {"runs": [["a", 1, 200]], "live": None}, {"runs": [], "live": ["a", -1]},
])
def test_comparison_report_is_checked(env, report):
    commands, _, token, _, _ = env
    with pytest.raises(ValueError, match="comparison"):
        commands.poll(W, True, machine_token=token, comparison=report)


def test_comparison_results_carry_the_model_name_from_the_catalog(env, monkeypatch):
    commands, clock, token, _, db = env
    import remote_worker_resource_reservations as reservations
    sha = "0123456789abcdef" * 4
    monkeypatch.setattr(reservations, "admitted_native_models", lambda _db: [
        {"model_id": 1, "version_id": 1, "name": "org/SmolLM2-135M-GGUF [x.gguf]", "sha256": sha, "size_bytes": 1}])
    with sqlite3.connect(db) as connection:
        connection.execute("CREATE TABLE IF NOT EXISTS league_models (id INTEGER)")
    commands.poll(W, True, machine_token=token, comparison={
        "runs": [["llama-" + sha[:16], 1, 200, 1, 0, 0, 5, 9, 1], ["llama-ffffffffffffffff"], ["nord-r13"]],
        "live": None})
    runs = rwc.read_commands(db, clock=clock)["workers"][0]["comparison"]["runs"]
    assert [run.get("model") for run in runs] == ["SmolLM2-135M-GGUF", None, None]


def test_phone_route_takes_the_llama_cpp_switch(tmp_path, monkeypatch):
    import remote_worker_phone_api as api
    db = tmp_path / "w.sqlite3"
    token = WorkerTokenStore(db).issue(W)
    monkeypatch.setenv(wca.ENV_SWITCH, "1")
    sent = []

    class Handler:
        def send_json(self, body, status=200):
            sent.append(status)

    def post(**extra):
        payload = {"worker_id": W, "token": token, "nonce": "a" * 32, "allowed": True, **extra}
        assert api.handle_phone_request(Handler(), "/api/remote-workers/command-poll", db, None,
                                        payload=payload, admit_identity=lambda *args: True)
        return sent[-1]

    assert post(llama_enabled=False) == 200
    assert rwc.read_commands(db)["workers"][0]["llama_enabled"] is False
    assert post(llama_enabled="no") != 200
    assert post(engines=[]) == 400


def test_compare_model_names_a_cached_file(env):
    commands, _, token, _, _ = env
    digest = "a" * 64
    commands.poll(W, True, machine_token=token, cached=[digest])
    with pytest.raises(rwc.CommandRefused, match="model"):
        commands.send(W, "compare_model", actor="arena", sha256="b" * 64)
    with pytest.raises(ValueError):
        commands.send(W, "compare_model", actor="arena")
    commands.send(W, "compare_model", actor="arena", sha256=digest)
    got = commands.poll(W, True, machine_token=token, cached=[digest])
    assert got["kind"] == "compare_model" and got["sha256"] == digest
    commands.report(W, got["command_id"], "done", None, machine_token=token)
    commands.send(W, "compare_model", actor="arena", sha256=digest)
    commands.send(W, "compare_pause", actor="arena")
    assert commands.poll(W, True, machine_token=token, cached=[digest])["kind"] == "compare_pause"


def test_open_wakes_the_app_and_marks_the_push(env, monkeypatch):
    commands, _, token, *_ = env
    commands.poll(W, True, machine_token=token)
    commands.register_push(W, "p" * 150, machine_token=token)
    sent = []
    monkeypatch.setattr(worker_push, "send", lambda token_, ttl, open_app=False: sent.append(open_app) or "sent")
    for kind in ("connect", "open"):
        command_id = commands.send(W, kind, actor="arena")["command_id"]
        worker_push.notify(commands, command_id)
        got = commands.poll(W, True, machine_token=token)
        assert got["kind"] == kind
        commands.report(W, command_id, "done", None, machine_token=token)
    assert sent == [False, True]
