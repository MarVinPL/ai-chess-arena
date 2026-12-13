from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_android_build_launcher import INV, SHA
from test_android_build_preflight import GOOD, NOW, P
from build_handoff import Handoff, CREDENTIAL
from build_launcher import Launcher, Store, unit_spec
from build_preflight import WRITE_ROOTS, Filesystem, GIB
from build_admission import Adapter
from test_android_shared_admission import Wire
from build_systemd import Backend
from build_unit_entry import monitor, build_plan


@pytest.fixture
def config(tmp_path):
    paths = {}
    for name in WRITE_ROOTS:
        directory = tmp_path / name
        directory.mkdir()
        paths[name] = str(directory)
    return Handoff(P, paths, dict.fromkeys(paths, 1024), GOOD.backup, "/usr")


def test_credential_binding(config):
    attempt = "a" * 32
    raw = config.encode(attempt, SHA)
    digest = sha256(raw).hexdigest()
    assert Handoff.decode(raw, attempt, SHA, digest) == config
    with pytest.raises(ValueError):
        Handoff.decode(raw + b" ", attempt, SHA, digest)
    with pytest.raises(ValueError):
        Handoff.decode(raw, "b" * 32, SHA, digest)
    with pytest.raises(ValueError):
        Handoff.decode(raw, attempt, "b" * 40, digest)
    with pytest.raises(ValueError):
        replace(config, paths={**config.paths, "logs": "/tmp/%n"}).encode(attempt, SHA)


def test_build_plan_uses_bound_roots_and_no_inherited_secrets(config, monkeypatch):
    monkeypatch.setenv("RELEASE_PASSWORD", "fixture")
    sdk = Path(config.paths["sdk"])
    toolchain = sdk / "ndk/27.2.12479018/build/cmake/android.toolchain.cmake"
    toolchain.parent.mkdir(parents=True)
    toolchain.touch()
    javac = Path(config.paths["sdk"]) / "bin/javac"
    javac.parent.mkdir()
    javac.touch()
    attempt = "a" * 32
    env, commands = build_plan(replace(config, java_home=str(sdk)), attempt)
    assert "RELEASE_PASSWORD" not in env
    assert env["TMPDIR"] == str(Path(config.paths["tmp"]) / ("tmp-" + attempt))
    assert env["CARGO_TARGET_DIR"] == config.paths["target"]
    assert env["CARGO_BUILD_JOBS"] == env["CMAKE_BUILD_PARALLEL_LEVEL"] == "1"
    gradle = Path(env["GRADLE_USER_HOME"]) / "gradle.properties"
    assert "org.gradle.daemon=false" in gradle.read_text()
    assert "org.gradle.workers.max=1" in gradle.read_text()
    assert commands[-1][-4:] == ("--target", "aarch64", "--ci", "--debug")


class Manager:
    def __init__(self, root):
        self.parent = root / "system.slice"
        self.parent.mkdir(parents=True)
        (self.parent / "cgroup.controllers").write_text("cpu memory io pids")
        self.calls = []
        self.properties = {}
        self.client_lost = False
        self.stop_lost = False

    def __call__(self, argv, timeout):
        self.calls.append(argv)
        if argv[0] == "/usr/bin/systemd-run":
            unit = next(arg.removeprefix("--unit=") for arg in argv if arg.startswith("--unit="))
            description = next(arg.removeprefix("--description=") for arg in argv
                               if arg.startswith("--description="))
            self.properties = dict(
                Id=unit, InvocationID=INV, ActiveState="active", SubState="running",
                ControlGroup="/system.slice/" + unit, LoadState="loaded", Transient="yes",
                Description=description, Result="success", ExecMainCode="0",
                ExecMainStatus="0", User="debian", KillMode="control-group", Delegate="no",
            )
            self.directory = self.parent / unit
            self.directory.mkdir()
            (self.directory / "cgroup.events").write_text("populated 1\n")
            if self.client_lost:
                raise TimeoutError()
            self.storage_properties = {
                k: next((arg.split("=", 2)[2] for arg in argv
                         if arg.startswith("--property=" + k + "=")), "")
                for k in ("RequiresMountsFor", "ProtectSystem", "ReadWritePaths")}
        elif argv[1] == "show" and "--property=RequiresMountsFor,ProtectSystem,ReadWritePaths" in argv:
            return SimpleNamespace(returncode=0, stdout="\n".join(
                f"{k}={v}" for k, v in self.storage_properties.items()))
        elif argv[1] == "stop":
            self.properties.update(Id=argv[-1], LoadState="not-found", ActiveState="inactive",
                                   SubState="dead", ControlGroup="", InvocationID="", Transient="no")
            if self.stop_lost:
                raise TimeoutError()
        output = "\n".join(f"{key}={value}" for key, value in self.properties.items())
        return SimpleNamespace(returncode=0, stdout=output)

    def prune(self, **unit_fields):
        (self.directory / "cgroup.events").unlink()
        self.directory.rmdir()
        self.properties.update(ControlGroup="", **unit_fields)


@pytest.fixture
def guarded(config, tmp_path, monkeypatch):
    import build_storage
    # Fake an approved legacy v2 profile; v1 remains a historical format only.
    config = replace(config, storage={"schema":1,"kind":"legacy","profile_sha256":"a"*64})
    monkeypatch.setattr(build_storage, "verify", lambda *a, **kw: {"fixture": True})
    monkeypatch.setattr(build_storage, "root_capacity", lambda: (1, 12*GIB, 500000))
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    cgroups = tmp_path / "cgroups"
    store = Store(state)
    manager = Manager(cgroups)
    # Test the real Backend argument/record checks without using root paths.
    import build_systemd
    monkeypatch.setattr(build_systemd,"trusted_entry",
        lambda: Path(build_systemd.__file__).absolute().with_name("build_unit_entry.py"))
    backend = Backend(P, Path(config.paths["worktree"]), SHA, manager, cgroups, store=store)

    wire = Wire()
    adapter = Adapter(wire)
    snapshot=replace(GOOD, filesystems=(Filesystem(1,12*GIB,500000,P.disk_min,True,
                                               sum(config.budgets.values())),))
    def client():
        return Launcher(Store(state), backend, lambda *a, **kw: snapshot,
                        clock=lambda: NOW, source_check=lambda *a: None)

    def start():
        return client().reserve_shared(P, config.paths, config.backup, SHA,
                                disk_budgets=config.budgets, handoff=config, adapter=adapter)
    return client, start, manager, backend


def test_ambiguous_start_is_adopted_from_exact_handoff(guarded):
    client, start, manager, backend = guarded
    manager.client_lost = True
    record = start()
    assert record["state"] == "UNKNOWN"
    assert record["invocation"] is None
    assert backend.store.credential_path(record["attempt"]).stat().st_mode & 0o777 == 0o600
    argv = manager.calls[0]
    assert "--expand-environment=no" in argv
    assert "--property=RemainAfterExit=yes" in argv
    assert "--property=KillMode=control-group" in argv
    assert str(backend.worktree / "remote_worker_gui/scripts/build_unit_entry.py") not in argv
    assert argv[-6:] == ["--reservation-id","c"*32,"--generation","1","--reserved-revision","2"]
    assert record["shared_admission"]["phase"] == "HOLD"
    assert f"--property=LoadCredential={CREDENTIAL}:{backend.store.credential_path(record['attempt'])}" in argv
    manager.properties["Description"] = "wrong"
    assert client().recover()["state"] == "UNKNOWN"
    with pytest.raises(RuntimeError):
        start()
    manager.properties["Description"] = "Arena Android build " + record["handoff"]
    recovered = client().recover()
    assert (recovered["state"], recovered["invocation"]) == ("RUNNING", INV)


def test_forged_unit_spec_is_never_started(guarded, config):
    _, _, manager, backend = guarded
    attempt = "a" * 32
    backend.store.write_handoff(attempt, config.encode(attempt, SHA))
    spec = unit_spec(P, attempt, backend.worktree, SHA, handoff=config,
                     credential=backend.store.credential_path(attempt))
    with pytest.raises(ValueError):
        backend.start_parked(replace(spec, argv=("/bin/sh",)))
    assert not manager.calls


@pytest.mark.parametrize(("result", "code", "state"), [
    ("oom-kill", "9", "OOM"), ("timeout", "15", "TIMEOUT"), ("exit-code", "72", "FAILED"),
])
def test_manager_result_survives_cgroup_pruning(guarded, result, code, state):
    client, start, manager, _ = guarded
    start()
    manager.prune(ActiveState="failed", SubState="failed", Result=result,
                  ExecMainCode="1", ExecMainStatus=code)
    assert client().recover()["state"] == state


def test_active_unit_requires_its_cgroup(guarded):
    client, start, manager, _ = guarded
    start()
    manager.prune()
    assert client().recover()["state"] == "UNKNOWN"
    with pytest.raises(RuntimeError):
        start()


def test_recovery_after_retained_success_is_collected_during_stop(guarded):
    client, start, manager, _ = guarded
    start()
    manager.prune(ActiveState="active", SubState="exited", ExecMainCode="1")
    manager.stop_lost = True
    assert client().recover()["state"] == "UNKNOWN"
    assert client().recover()["state"] == "SUCCESS"


def test_lost_cancel_retries_only_the_bound_invocation(guarded):
    client, start, manager, backend = guarded
    record = start()
    record.update(state="STOPPING", cancel_requested=True)
    backend.store.write(record)
    assert client().recover()["state"] == "STOPPING"
    assert manager.calls[-1] == ["/usr/bin/systemctl", "kill", "--kill-whom=main",
                                 "--signal=SIGUSR1", record["unit"]]
    manager.prune(ActiveState="failed", SubState="failed", Result="exit-code",
                  ExecMainCode="1", ExecMainStatus="76")
    assert client().recover()["state"] == "CANCELLED"


def test_watchdog_exit_leaves_remaining_commands_unstarted(tmp_path):
    spawned = []
    samples = iter((None, None, "disk"))

    def spawn(argv, **kwargs):
        spawned.append(argv)
        return SimpleNamespace(poll=lambda: None)

    exit_code = monitor((("first",), ("second",)), root=tmp_path, env={},
                        check=lambda: next(samples), spawn=spawn, sleep=lambda _: None)
    assert exit_code == 72
    assert spawned == [("first",)]

def test_historical_v1_cannot_authorize_new_parked_unit(guarded,config):
    _,_,manager,backend=guarded
    attempt="a"*32
    raw=config.encode(attempt,SHA)
    backend.store.write_handoff(attempt,raw)
    spec=unit_spec(P,attempt,backend.worktree,SHA,handoff=config,
                   credential=backend.store.credential_path(attempt))
    with pytest.raises(ValueError,match="Historical handoff"):
        backend.start_parked(spec)
    assert not manager.calls
