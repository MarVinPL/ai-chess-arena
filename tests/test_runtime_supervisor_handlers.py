import hashlib
import os
import sqlite3

import pytest

from dataclasses import replace

from runtime_supervisor import RuntimeSupervisor, SQLiteRuntimeUnitStore
from runtime_systemd import build_runtime_unit_spec
from runtime_resource_policy import model_memory_limit_bytes
from runtime_socket_handoff import SocketHandoffSpec, create_handoff
from runtime_supervisor_authority import RuntimeJobAuthorization
from runtime_supervisor_handlers import (
    RuntimeSupervisorHandlerError,
    RuntimeSupervisorHandlers,
)


class FakeBackend:
    def __init__(self, store=None, fail_start=False):
        self.store = store
        self.fail_start = fail_start
        self.started = []
        self.stopped = []

    def start(self, spec, argv):
        if self.store is not None:
            lease = self.store.get(int(argv[-1]))
            assert lease is not None and lease.state == "start_pending"
        self.started.append((spec, argv))
        if self.fail_start:
            raise OSError("ambiguous simulated systemd start")

    def stop(self, unit_name):
        self.stopped.append(unit_name)


class PolicyRuntimeSupervisor(RuntimeSupervisor):
    def _validate(self, spec, argv):
        expected = (
            "/usr/local/lib/ai-chess-arena-runtime/runtime_worker",
            "--job", spec.unit_name.removeprefix("ai-chess-arena-runtime-").removesuffix(".service"),
        )
        assert argv == expected
        job_id = int(expected[-1])
        assert spec.unit_name == f"ai-chess-arena-runtime-{job_id}.service"
        properties = spec.as_dict()
        assert properties["User"] == "arena-runtime"
        assert properties["Group"] == "arena-runtime"
        assert properties["PrivateNetwork"] == "yes"
        assert properties["KillMode"] == "control-group"
        assert properties["ReadOnlyPaths"] == "/usr/local/lib/ai-chess-arena-runtime"
        assert properties["BindReadOnlyPaths"].startswith(
            f"/var/lib/arena-handoff/job-{job_id}/model.gguf:"
        )
        return job_id


class FakeAuthority:
    def __init__(self, auth, fail_on_call=None, changed_on_second=False):
        self.auth = auth
        self.calls = 0
        self.fail_on_call = fail_on_call
        self.changed_on_second = changed_on_second

    def resolve_start(self, job_id):
        self.calls += 1
        if self.fail_on_call == self.calls:
            raise PermissionError("permission revoked")
        if self.changed_on_second and self.calls == 2:
            return RuntimeJobAuthorization(
                **{**self.auth.__dict__, "artifact_sha256": "c" * 64}
            )
        return self.auth


def harness(tmp_path, *, fail_start=False, authority_options=None, persist_override=None):
    db = tmp_path / "arena.sqlite3"
    with sqlite3.connect(db) as connection:
        connection.execute("CREATE TABLE runtime_test_jobs(id INTEGER PRIMARY KEY,status TEXT,cancel_requested INTEGER NOT NULL DEFAULT 0)")
        connection.execute("INSERT INTO runtime_test_jobs(id,status) VALUES(7,'running')")
    store = SQLiteRuntimeUnitStore(db)
    backend = FakeBackend(store=store, fail_start=fail_start)
    supervisor = PolicyRuntimeSupervisor(
        backend=backend,
        persist=persist_override or store.persist,
        set_state=store.set_state,
        load_recoverable=store.load_recoverable,
    )

    quarantine = tmp_path / "quarantine"
    quarantine.mkdir(mode=0o700)
    source_dir = quarantine / "download"
    source_dir.mkdir(mode=0o700)
    source = source_dir / "model.quarantine"
    content = b"verified artifact for supervisor handler"
    source.write_bytes(content)

    handoff = tmp_path / "handoff"
    handoff.mkdir(mode=0o711)
    os.chmod(handoff, 0o711)
    os.chown(handoff, os.getuid(), os.getgid())
    output_root = tmp_path / "output"
    output_root.mkdir(mode=0o755)
    os.chmod(output_root, 0o755)
    os.chown(output_root, os.getuid(), os.getgid())

    auth = RuntimeJobAuthorization(
        job_id=7, model_id=3, repo_id="org/model", revision="a" * 40,
        artifact_key=f"hf:org/model|{'a' * 40}|model.gguf",
        artifact_sha256=hashlib.sha256(content).hexdigest(),
        source_path=str(source), size_bytes=len(content),
        permission_request_id=9, batch_id=4, timeout_seconds=120,
        authorized_at="2030-01-01T00:00:00Z",
    )
    authority = FakeAuthority(auth, **(authority_options or {}))
    def test_spec_builder(auth, handoff_result, socket_handoff):
        memory_max = model_memory_limit_bytes(auth.size_bytes)
        base = build_runtime_unit_spec(
            job_id=auth.job_id, runtime_user="arena-runtime", runtime_group="arena-runtime",
            artifact_path=f"/var/lib/arena-handoff/job-{auth.job_id}/model.gguf",
            artifact_mount_path=f"/run/arena-runtime/job-{auth.job_id}/model.gguf",
            output_dir=f"/run/arena-runtime/job-{auth.job_id}",
            api_uid=os.getuid(), api_gid=os.getgid(),
            memory_max_bytes=memory_max, memory_swap_max_bytes=0,
            cpu_quota_percent=100, tasks_max=8, runtime_seconds=auth.timeout_seconds,
        )
        properties = []
        canonical_output = f"/run/arena-runtime/job-{auth.job_id}"
        temp_output = str(socket_handoff.directory)
        for key, value in base.properties:
            if key in {"ReadWritePaths", "WorkingDirectory"}:
                value = value.replace(canonical_output, temp_output)
            elif key == "BindReadOnlyPaths":
                value = value.replace(
                    canonical_output + "/model.gguf",
                    temp_output + "/model.gguf",
                )
            properties.append((key, value))
        properties = tuple(properties)
        return replace(base, properties=properties)

    handlers = RuntimeSupervisorHandlers(
        authority=authority, supervisor=supervisor, lease_store=store,
        quarantine_root=quarantine, handoff_root=handoff, output_root=output_root,
        runtime_uid=os.getuid(), runtime_gid=os.getgid(),
        api_uid=os.getuid(), api_gid=os.getgid(),
        supervisor_uid=os.getuid(), supervisor_gid=os.getgid(),
        spec_builder=test_spec_builder,
    )
    return handlers, store, backend, authority, handoff, output_root


def test_start_persists_exact_lease_before_backend_and_keeps_handoff(tmp_path):
    handlers, store, backend, authority, handoff, output_root = harness(tmp_path)
    result = handlers.start(7)
    assert result == {
        "job_id": 7,
        "unit_name": "ai-chess-arena-runtime-7.service",
        "lease_state": "active",
        "unit_state": "start_requested",
    }
    assert authority.calls == 3
    assert store.get(7).state == "active"
    assert backend.started[0][1] == (
        "/usr/local/lib/ai-chess-arena-runtime/runtime_worker", "--job", "7"
    )
    assert dict(backend.started[0][0].properties)["MemoryMax"] == str(
        model_memory_limit_bytes(len(b"verified artifact for supervisor handler"))
    )
    assert (handoff / "job-7" / "model.gguf").is_file()
    assert (output_root / "job-7").is_dir()


def test_stop_targets_persisted_unit_then_removes_handoff(tmp_path):
    handlers, store, backend, _, handoff, output_root = harness(tmp_path)
    handlers.start(7)
    result = handlers.stop(7)
    assert result["lease_state"] == "stopped"
    assert backend.stopped == ["ai-chess-arena-runtime-7.service"]
    assert store.get(7).state == "stopped"
    assert not (handoff / "job-7").exists()
    assert not (output_root / "job-7").exists()


def test_ambiguous_backend_start_keeps_handoff_for_recovery(tmp_path):
    handlers, store, backend, _, handoff, output_root = harness(tmp_path, fail_start=True)
    with pytest.raises(RuntimeSupervisorHandlerError, match="uncertain"):
        handlers.start(7)
    assert store.get(7).state == "start_uncertain"
    assert (handoff / "job-7" / "model.gguf").is_file()
    assert (output_root / "job-7").is_dir()
    result = handlers.recover()
    assert result["count"] == 1
    assert result["cleaned_handoffs"] == [7]
    assert backend.stopped == ["ai-chess-arena-runtime-7.service"]
    assert not (handoff / "job-7").exists()
    assert not (output_root / "job-7").exists()


def test_second_authority_check_failure_cleans_unleased_handoff(tmp_path):
    handlers, store, backend, _, handoff, output_root = harness(
        tmp_path, authority_options={"fail_on_call": 2}
    )
    with pytest.raises(RuntimeSupervisorHandlerError):
        handlers.start(7)
    assert store.get(7) is None
    assert backend.started == []
    assert not (handoff / "job-7").exists()
    assert not (output_root / "job-7").exists()


def test_changed_authorization_during_handoff_is_rejected_and_cleaned(tmp_path):
    handlers, store, backend, _, handoff, output_root = harness(
        tmp_path, authority_options={"changed_on_second": True}
    )
    with pytest.raises(RuntimeSupervisorHandlerError, match="changed"):
        handlers.start(7)
    assert store.get(7) is None
    assert backend.started == []
    assert not (handoff / "job-7").exists()
    assert not (output_root / "job-7").exists()


def test_persistence_failure_never_starts_backend_and_cleans_handoff(tmp_path):
    def fail_persist(_record):
        raise OSError("lease database unavailable")
    handlers, store, backend, _, handoff, output_root = harness(
        tmp_path, persist_override=fail_persist
    )
    with pytest.raises(RuntimeSupervisorHandlerError):
        handlers.start(7)
    assert store.get(7) is None
    assert backend.started == []
    assert not (handoff / "job-7").exists()
    assert not (output_root / "job-7").exists()


def test_status_reports_durable_lease_not_claimed_live_systemd_state(tmp_path):
    handlers, store, _, _, _, _ = harness(tmp_path)
    assert handlers.status(7) == {
        "job_id": 7, "lease_exists": False, "lease_state": "absent"
    }
    handlers.start(7)
    status = handlers.status(7)
    assert status["lease_state"] == "active"
    assert status["unit_name"] == "ai-chess-arena-runtime-7.service"


def test_stop_without_durable_lease_is_refused(tmp_path):
    handlers, _, backend, _, _, _ = harness(tmp_path)
    with pytest.raises(RuntimeSupervisorHandlerError, match="No durable"):
        handlers.stop(7)
    assert backend.stopped == []


def test_recovery_removes_handoff_without_lease_because_unit_start_requires_prior_lease(tmp_path):
    handlers, _, _, _, handoff, output_root = harness(tmp_path)
    handlers.start(7)
    # Simulate a stale unleased handoff belonging to a different job ID.
    orphan = handoff / "job-8"
    orphan.mkdir(mode=0o700)
    os.chown(orphan, os.getuid(), os.getgid())
    (orphan / "model.gguf").write_bytes(b"orphan")
    os.chmod(orphan / "model.gguf", 0o400)
    os.chown(orphan / "model.gguf", os.getuid(), os.getgid())
    orphan_output = SocketHandoffSpec(
        8, os.getuid(), os.getgid(), output_root=output_root
    )
    create_handoff(
        orphan_output, supervisor_uid=os.getuid(), supervisor_gid=os.getgid()
    )
    result = handlers.recover()
    assert 8 in result["cleaned_handoffs"]
    assert not orphan.exists()
    assert not orphan_output.directory.exists()
    # The active job is stopped by recovery and cleaned too.
    assert 7 in result["cleaned_handoffs"]
    assert not (output_root / "job-7").exists()


def test_narrow_ipc_round_trip_uses_trusted_start_stop_status_handlers(tmp_path):
    import threading
    import time
    from runtime_supervisor_ipc import supervisor_request

    handlers, store, backend, _, _, _ = harness(tmp_path)
    socket_path = tmp_path / "supervisor.sock"
    server = handlers.make_ipc_server(socket_path, allowed_uid=os.getuid())
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    # Filesystem presence precedes listen(); wait for the server's explicit
    # readiness event so CI runners cannot race the bind/listen transition.
    assert server.ready.wait(timeout=2)
    try:
        assert supervisor_request(socket_path, "status", 7) == {
            "job_id": 7, "lease_exists": False, "lease_state": "absent"
        }
        from runtime_supervisor_ipc import SupervisorIPCError
        with pytest.raises(SupervisorIPCError):
            supervisor_request(socket_path, "start", 7)
        assert not backend.started
        assert supervisor_request(socket_path, "recover")["complete"]
        started = supervisor_request(socket_path, "start", 7)
        assert started["unit_state"] == "start_requested"
        assert supervisor_request(socket_path, "status", 7)["lease_state"] == "active"
        stopped = supervisor_request(socket_path, "stop", 7)
        assert stopped["lease_state"] == "stopped"
        recovery = supervisor_request(socket_path, "recover")
        assert recovery == {"count": 0, "cleaned_handoffs_count": 0, "complete": True}
        assert backend.stopped == ["ai-chess-arena-runtime-7.service"]
    finally:
        server.shutdown()
        thread.join(timeout=2)


def test_final_authority_check_after_lease_persistence_aborts_before_backend(tmp_path):
    handlers, store, backend, _, handoff, output_root = harness(
        tmp_path, authority_options={"fail_on_call": 3}
    )
    with pytest.raises(RuntimeSupervisorHandlerError):
        handlers.start(7)
    assert store.get(7).state == "stopped"
    assert backend.started == []
    assert not (handoff / "job-7").exists()
    assert not (output_root / "job-7").exists()


def test_production_handler_rejects_overlapping_runtime_and_api_identity(tmp_path):
    handlers, store, backend, authority, handoff, output_root = harness(tmp_path)
    with pytest.raises(ValueError, match="distinct"):
        RuntimeSupervisorHandlers(
            authority=authority, supervisor=handlers._supervisor, lease_store=store,
            quarantine_root=handlers._quarantine_root, handoff_root=handoff,
            output_root=output_root, runtime_uid=os.getuid(), runtime_gid=os.getgid(),
            api_uid=os.getuid(), api_gid=os.getgid(),
            supervisor_uid=os.getuid(), supervisor_gid=os.getgid(),
        )


def test_ipc_server_refuses_peer_uid_different_from_configured_api(tmp_path):
    handlers, _, _, _, _, _ = harness(tmp_path)
    with pytest.raises(RuntimeSupervisorHandlerError, match="peer UID"):
        handlers.make_ipc_server(tmp_path / "supervisor.sock", allowed_uid=os.getuid() + 1)


def test_recovery_only_handler_rejects_runtime_start(tmp_path):
    handlers, *_ = harness(tmp_path)
    handlers._allow_start = False
    with pytest.raises(RuntimeSupervisorHandlerError, match="recovery-only"):
        handlers.start(7)


def test_ipc_start_reports_each_completed_copy_block(tmp_path, monkeypatch):
    import runtime_artifact_handoff as artifact

    handlers, store, backend, authority, *_ = harness(tmp_path)
    server = handlers.make_ipc_server(tmp_path / "ipc.sock", allowed_uid=os.getuid())
    assert server.handlers["recover"]()["complete"]
    monkeypatch.setattr(artifact, "_CHUNK_BYTES", 8)
    progress = []
    monkeypatch.setattr(server.poll_progress, "set", lambda: progress.append(authority.calls))
    server.handlers["start"](7)
    assert progress == [1] * ((authority.auth.size_bytes + 7) // 8)
    assert authority.calls == 3 and len(backend.started) == 1
    assert store.get(7).state == "active"


@pytest.mark.parametrize("expire_at", ["copy", "final"])
def test_expired_start_cannot_launch_or_refresh_watchdog(tmp_path, monkeypatch, expire_at):
    from types import SimpleNamespace
    import runtime_supervisor_handlers as module

    handlers, store, backend, authority, handoff, output = harness(tmp_path)
    def clock():
        expired = authority.calls >= (1 if expire_at == "copy" else 3)
        return 1800.0 if expired else 0.0

    monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=clock))
    progress = []
    with pytest.raises(RuntimeSupervisorHandlerError, match="deadline"):
        handlers.start(7, on_progress=lambda: progress.append(True))
    assert progress == ([] if expire_at == "copy" else [True])
    assert not backend.started
    assert store.get(7) is None or store.get(7).state == "stopped"
    assert not (handoff / "job-7").exists()
    assert not (output / "job-7").exists()


@pytest.mark.parametrize("action,limit", [("stop", 120), ("recover", 1800)])
@pytest.mark.parametrize("expired", [False, True])
def test_ipc_stop_progress_budget_never_cancels_stop(tmp_path, monkeypatch, action, limit, expired):
    from types import SimpleNamespace
    import runtime_supervisor_handlers as module

    handlers, store, backend, *_ = harness(tmp_path)
    handlers.start(7)
    server = handlers.make_ipc_server(tmp_path / "ipc.sock", allowed_uid=os.getuid())
    now = [0]
    monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: now[0]))
    progress = []
    monkeypatch.setattr(server.poll_progress, "set", lambda: progress.append(store.get(7).state))
    original = backend.stop

    def stop(unit):
        now[0] = limit if expired else limit - 1
        original(unit)

    monkeypatch.setattr(backend, "stop", stop)
    if action == "stop":
        assert server.handlers[action](7)["lease_state"] == "stopped"
        assert progress == (["stop_pending"] if expired else ["stop_pending", "stopped"])
    else:
        assert server.handlers[action]()["count"] == 1
        assert progress == ([] if expired else ["stopped"] * 3)
    assert store.get(7).state == "stopped"
    assert backend.stopped == ["ai-chess-arena-runtime-7.service"]


@pytest.mark.parametrize("action", ["stop", "recover"])
def test_failed_progress_reporting_does_not_interrupt_stop(tmp_path, action):
    handlers, store, backend, *_ = harness(tmp_path)
    handlers.start(7)

    def broken():
        raise OSError("progress unavailable")

    if action == "stop":
        handlers.stop(7, on_progress=broken)
    else:
        handlers.recover(on_progress=broken)
    assert backend.stopped == ["ai-chess-arena-runtime-7.service"]
    assert store.get(7).state == "stopped"


@pytest.mark.parametrize("state", ["stop_pending", "recovery_stop_pending"])
def test_new_ipc_server_requires_confirmed_recovery(tmp_path, state, monkeypatch):
    from runtime_supervisor import RuntimeUnitRecord

    handlers, store, backend, authority, *_ = harness(tmp_path)
    unit = "ai-chess-arena-runtime-8.service"
    with sqlite3.connect(store.database_path) as db:
        db.execute("INSERT INTO runtime_test_jobs(id,status) VALUES(8,'running')")
    store.persist(RuntimeUnitRecord(8, unit, "start_pending"))
    store.set_state(8, "active")
    store.set_state(8, state)
    ipc = handlers.make_ipc_server(tmp_path / "ipc.sock", allowed_uid=os.getuid()).handlers
    with pytest.raises(RuntimeSupervisorHandlerError, match="recovery required"):
        ipc["start"](7)
    assert not backend.started and not authority.calls
    with monkeypatch.context() as patch:
        def fail_stop(name):
            assert name == unit
            raise OSError("STOP unconfirmed")

        patch.setattr(backend, "stop", fail_stop)
        with pytest.raises(OSError):
            ipc["recover"]()
    with pytest.raises(RuntimeSupervisorHandlerError, match="recovery required"):
        ipc["start"](7)
    assert ipc["recover"]()["count"] == 1
    assert backend.stopped == [unit] and not backend.started
    assert store.get(8).state == "stopped"
    assert ipc["start"](7)["lease_state"] == "active"


def test_recovery_recheck_failure_closes_previously_open_gate(tmp_path, monkeypatch):
    handlers, store, backend, *_ = harness(tmp_path)
    ipc = handlers.make_ipc_server(tmp_path / "ipc.sock", allowed_uid=os.getuid()).handlers
    assert ipc["recover"]()["complete"]
    with monkeypatch.context() as patch:
        patch.setattr(store, "load_recoverable", lambda: (object(),))
        with pytest.raises(RuntimeSupervisorHandlerError, match="unresolved"):
            ipc["recover"]()
    with pytest.raises(RuntimeSupervisorHandlerError, match="recovery required"):
        ipc["start"](7)
    assert not backend.started


def test_new_pending_stop_during_copy_blocks_backend(tmp_path, monkeypatch):
    from runtime_supervisor import RuntimeUnitRecord

    handlers, store, backend, *_ = harness(tmp_path)
    ipc = handlers.make_ipc_server(tmp_path / "ipc.sock", allowed_uid=os.getuid()).handlers
    assert ipc["recover"]()["complete"]
    load = store.load_recoverable

    def snapshot():
        records = load()
        if records:
            return records + (RuntimeUnitRecord(8, "ai-chess-arena-runtime-8.service", "stop_pending"),)
        return records

    monkeypatch.setattr(store, "load_recoverable", snapshot)
    with pytest.raises(RuntimeSupervisorHandlerError, match="pending leases"):
        ipc["start"](7)
    assert not backend.started and store.get(7).state == "stopped"


def test_recovery_only_ipc_never_opens_start(tmp_path):
    handlers, _, backend, authority, *_ = harness(tmp_path)
    handlers._allow_start = False
    ipc = handlers.make_ipc_server(tmp_path / "ipc.sock", allowed_uid=os.getuid()).handlers
    assert ipc["recover"]()["complete"]
    with pytest.raises(RuntimeSupervisorHandlerError):
        ipc["start"](7)
    assert not backend.started and not authority.calls


def test_pending_transition_closes_gate_before_handoff(tmp_path, monkeypatch):
    from runtime_supervisor import RuntimeUnitRecord

    handlers, store, backend, authority, *_ = harness(tmp_path)
    ipc = handlers.make_ipc_server(tmp_path / "ipc.sock", allowed_uid=os.getuid()).handlers
    assert ipc["recover"]()["complete"]
    pending = RuntimeUnitRecord(8, "ai-chess-arena-runtime-8.service", "start_uncertain")
    with monkeypatch.context() as patch:
        patch.setattr(store, "load_recoverable", lambda: (pending,))
        with pytest.raises(RuntimeSupervisorHandlerError, match="Unresolved lease"):
            ipc["start"](7)
    with pytest.raises(RuntimeSupervisorHandlerError, match="recovery required"):
        ipc["start"](7)
    assert not backend.started and not authority.calls
