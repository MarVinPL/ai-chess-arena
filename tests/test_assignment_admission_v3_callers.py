"""Offline-only V3 Arena and sandbox CLI caller qualification."""
import hashlib
import sqlite3
import sys
from contextlib import closing

import pytest

import server
import remote_worker_phone_sandbox as sandbox_cli
from assignment_admission_fixture import FIXTURE_SELECTOR, seed_assignment_admission
from remote_worker_inference_delivery import WorkerInferenceDelivery
from remote_worker_tokens import WorkerTokenStore
from test_assignment_admission_v3 import assignment_fixture, DIGEST


def _player(**changes):
    return dict(model_id=1, version_id=1, model_sha256=DIGEST, **changes)


def test_arena_pins_existing_exact_decision_without_writing(tmp_path):
    path = tmp_path / "synthetic.sqlite"
    seed_assignment_admission(path, DIGEST)
    original = _player()
    with closing(sqlite3.connect(path)) as db:
        db.execute("BEGIN")
        before = db.total_changes
        assert server._phone_player_decision_id(db, original) == 1
        assert original == _player()
        assert db.total_changes == before


@pytest.mark.parametrize("condition", ["no_snapshot", "wrong_version", "wrong_artifact", "revoked", "stale_decision"])
def test_arena_rejects_unqualified_selection(tmp_path, condition):
    path = tmp_path / "synthetic.sqlite"
    seed_assignment_admission(path, DIGEST)
    player = _player()
    with closing(sqlite3.connect(path)) as db:
        if condition == "wrong_version":
            player["version_id"] = 2
        if condition == "wrong_artifact":
            player["model_sha256"] = ("0" if DIGEST != "0" * 64 else "1") * 64
        if condition == "revoked":
            db.execute("UPDATE model_admission_decisions SET status='revoked'")
            db.commit()
        if condition == "stale_decision":
            player["decision_id"] = 2
        if condition != "no_snapshot":
            db.execute("BEGIN")
        with pytest.raises(ValueError):
            server._phone_player_decision_id(db, player)


def test_arena_selection_is_rechecked_when_new_assignment_is_saved(tmp_path):
    path, delivery, worker, job = assignment_fixture(tmp_path)
    player = _player()
    with closing(sqlite3.connect(path)) as db:
        db.execute("BEGIN")
        player["decision_id"] = server._phone_player_decision_id(db, player)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""INSERT INTO model_admission_history
            SELECT 2,model_id,event,repo_id,revision,snapshot_json
            FROM model_admission_history WHERE id=1""")
    selector = dict(model_id=player["model_id"], version_id=player["version_id"],
                    decision_id=player["decision_id"], scope="PURE_AI")
    with pytest.raises(ValueError):
        delivery.assign_from_arena(worker, job, admission=selector)
    assert delivery.jobs.state(worker) == "idle_confirmed"
    assert delivery.poll_assigned_job(worker) == {"state": "none"}


def test_arena_mode_keeps_existing_caller_wiring():
    # Static check only: never run the production tournament or runtime.
    import ast
    import inspect
    source = inspect.getsource(server.tournament_loop.__wrapped__)
    tree = ast.parse(source)
    pins = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.If)
        and isinstance(node.test, ast.Name) and node.test.id == "phone_inference_enabled"
        and any(isinstance(c, ast.Call) and isinstance(c.func, ast.Name)
                and c.func.id == "_phone_player_decision_id" for c in ast.walk(node))
    ]
    assert len(pins) == 1
    assert "player['decision_id'] = _phone_player_decision_id(c, player)" in source
    assert "move_provider=phone_move_provider" in source


CLI_WORKER = "worker_fixture_638_cli"


def _cli_args(path, *, decision="1"):
    return ["sandbox", "arm", "--db", str(path), "--worker-id", CLI_WORKER,
            "--sha256", DIGEST, "--model-id", "1", "--version-id", "1",
            "--decision-id", decision]


@pytest.mark.parametrize("flag", ["--sha256", "--model-id", "--version-id", "--decision-id"])
def test_cli_requires_explicit_complete_selector(tmp_path, monkeypatch, flag):
    path = tmp_path / "not-created.sqlite"
    args = _cli_args(path)
    i = args.index(flag)
    del args[i:i+2]
    monkeypatch.setattr(sys, "argv", args)
    monkeypatch.setattr(sandbox_cli, "arm_one_job", lambda *a, **k: pytest.fail("invalid selector reached caller"))
    with pytest.raises(SystemExit) as exc:
        sandbox_cli.main()
    assert exc.value.code == 2
    assert not path.exists()


@pytest.mark.parametrize("flag,value", [
    ("--model-id", "0"), ("--version-id", "-1"), ("--decision-id", "bad"),
    ("--sha256", "bad"),
])
def test_cli_rejects_invalid_selector_before_storage(tmp_path, monkeypatch, flag, value):
    path = tmp_path / "not-created.sqlite"
    args = _cli_args(path)
    args[args.index(flag)+1] = value
    monkeypatch.setattr(sys, "argv", args)
    monkeypatch.setattr(sandbox_cli, "arm_one_job", lambda *a, **k: pytest.fail("invalid selector reached caller"))
    with pytest.raises(SystemExit) as exc:
        sandbox_cli.main()
    assert exc.value.code == 2
    assert not path.exists()


def test_cli_non_arm_action_rejects_selector(tmp_path, monkeypatch):
    path = tmp_path / "not-created.sqlite"
    monkeypatch.setattr(sys, "argv", ["sandbox", "status", "--db", str(path), "--model-id", "1"])
    monkeypatch.setattr(sandbox_cli, "status", lambda *a, **k: pytest.fail("invalid selector reached status"))
    with pytest.raises(SystemExit) as exc:
        sandbox_cli.main()
    assert exc.value.code == 2
    assert not path.exists()


def test_cli_passes_only_explicit_local_selector(tmp_path, monkeypatch):
    path = tmp_path / "not-created.sqlite"
    calls = []
    monkeypatch.setattr(sys, "argv", _cli_args(path))
    monkeypatch.setattr(sandbox_cli, "arm_one_job", lambda *a, **k: calls.append((a, k)))
    sandbox_cli.main()
    assert calls == [((path, CLI_WORKER, DIGEST), {"admission": FIXTURE_SELECTOR})]
    assert not path.exists()


def test_cli_synthetic_assignment_keeps_reference_unchanged(tmp_path, monkeypatch):
    source = tmp_path / "synthetic-reference.sqlite"
    token = WorkerTokenStore(source).issue(CLI_WORKER, ttl_seconds=600)
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    destination = tmp_path / "isolated" / "arena.sqlite"
    sandbox_cli.prepare_sandbox(destination, source, CLI_WORKER)
    assert WorkerTokenStore(destination).authenticate(CLI_WORKER, token)
    delivery = WorkerInferenceDelivery(destination)
    assert delivery.register_local_ready(CLI_WORKER, DIGEST, machine_token=token) == "ready"
    monkeypatch.setattr(sys, "argv", _cli_args(destination))
    # Missing sandbox-local policy is never repaired from the reference DB.
    with pytest.raises(ValueError):
        sandbox_cli.main()
    assert delivery.jobs.state(CLI_WORKER) == "idle_confirmed"
    seed_assignment_admission(destination, DIGEST)
    monkeypatch.setattr(sys, "argv", _cli_args(destination, decision="2"))
    with pytest.raises(ValueError):
        sandbox_cli.main()
    assert delivery.jobs.state(CLI_WORKER) == "idle_confirmed"
    monkeypatch.setattr(sys, "argv", _cli_args(destination))
    sandbox_cli.main()
    assert delivery.poll_assigned_job(CLI_WORKER)["state"] == "assigned"
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before
