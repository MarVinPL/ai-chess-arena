"""ADM-D.3 source-only entrypoint tests; no service, compilation, or network."""
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import runpy
import sys
import pytest
from test_android_build_preflight import P
from test_android_build_launcher import SHA, INV
from build_admission import PublishedGate, canonical, MAX_AGE_NS
from build_unit_entry import monitor
from build_launcher import unit_spec
from build_systemd import Backend, trusted_entry

IDENT = dict(source_sha=SHA,attempt_id="1"*32,
             handoff_sha256="2"*64,profile_sha256="3"*64)
BOOT="4"*32
RESERVATION="5"*32


class Publication:
    def __init__(self):
        self.now=1_000_000_000
        self.record=None
        self.gate=PublishedGate(IDENT,RESERVATION,1,2,BOOT,INV,
            read=self.read,clock=lambda:self.now,sleep=self.sleep)
    def read(self, attempt):
        assert attempt==IDENT["attempt_id"]
        if self.record is None:
            raise FileNotFoundError
        return dict(self.record)
    def sleep(self, seconds):
        self.now+=round(seconds*1_000_000_000)
    def publish(self, revision=3, **changes):
        self.record=dict(schema=1,identity_sha256=sha256(canonical(IDENT)).hexdigest(),
            grant_sha256="6"*64,boot_id=BOOT,sampled_ns=self.now,
            valid_until_ns=self.now+MAX_AGE_NS,reservation_id=RESERVATION,
            fencing_generation=1,revision=revision,state="RUNNING",invocation_id=INV)
        self.record.update(changes)


def test_absent_publication_parks_and_fails_closed():
    p=Publication()
    assert p.gate.check() is False
    assert p.now>=p.gate.opened+10_000_000_000
    p.publish()
    assert p.gate.check() is False


@pytest.mark.parametrize("changes",[
    dict(revision=2),dict(state="RESERVED"),dict(boot_id="7"*32),
    dict(invocation_id="7"*32),dict(reservation_id="7"*32),
    dict(fencing_generation=True),dict(identity_sha256="0"*64),
    dict(valid_until_ns=1),dict(schema=True),dict(unexpected=1)])
def test_wrong_or_stale_initial_binding_refused(changes):
    p=Publication()
    p.publish()
    p.record.update(changes)
    assert p.gate.check() is False


def test_new_checkpoint_and_no_revival_after_expiry():
    p=Publication()
    p.publish()
    assert p.gate.check()
    p.now+=1
    p.publish(4)
    assert p.gate.check()
    assert p.gate.valid()
    p.now=p.record["valid_until_ns"]
    p.publish(5)
    assert p.gate.valid() is False
    assert p.gate.check() is False


def test_cached_revision_cannot_be_renewed():
    p=Publication()
    p.publish()
    assert p.gate.check()
    p.now+=1
    p.publish(3)
    assert p.gate.valid() is False


def test_seen_new_revision_cannot_roll_back_before_consumption():
    p=Publication()
    p.publish()
    assert p.gate.check()
    original=dict(p.record)
    p.now+=1
    p.publish(4)
    assert p.gate.valid()
    p.record=original
    assert p.gate.valid() is False


def test_unprotected_controller_tree_refused():
    import build_systemd
    if Path(build_systemd.__file__).stat().st_uid == 0:
        pytest.skip("Root-owned test source")
    with pytest.raises(ValueError,match="Unprotected controller"):
        trusted_entry()


def test_direct_backend_start_refused_before_manager(tmp_path):
    backend=Backend(P,tmp_path,SHA,runner=lambda *a,**kw:pytest.fail("manager called"),
                    store=object())
    with pytest.raises(ValueError,match="Shared admission required"):
        backend.start(unit_spec(P,"a"*32,tmp_path,SHA))


def test_checkpoint_loss_stops_without_waiting_for_new_phase():
    p=Publication()
    p.publish()
    assert p.gate.check()
    p.publish(4)
    spawned=[]
    class Child:
        def poll(self):
            p.record=None
            return None
    def spawn(argv,**kw):
        spawned.append(argv)
        return Child()
    assert monitor((("first",),("second",)),root=Path("/fixture"),env={},
        check=lambda:None,spawn=spawn,sleep=p.sleep,
        admission_check=p.gate.check,admission_valid=p.gate.valid,
        checkpoint_clock=lambda:p.now/1e9)==70
    assert spawned==[("first",)]


def test_expiry_during_pre_spawn_local_check_denies():
    p=Publication()
    p.publish()
    assert p.gate.check()
    p.publish(4)
    def local():
        p.now=p.record["valid_until_ns"]
    calls=[]
    assert monitor((("first",),),root=Path("/fixture"),env={},
        check=local,spawn=lambda *a,**kw:calls.append(a),
        admission_check=p.gate.check,admission_valid=p.gate.valid,
        checkpoint_clock=lambda:p.now/1e9)==70
    assert not calls


def test_standalone_start_denied_before_state_or_service_access(monkeypatch,capsys):
    module=runpy.run_path(str(Path(__file__).parents[1]/
        "remote_worker_gui/scripts/android-build-guard.py"))
    monkeypatch.setattr(sys,"argv",["android-build-guard.py","start",
        "--sha",SHA,"--write-roots","/nonexistent","--disk-budgets-json","/nonexistent",
        "--java-home","/nonexistent","--backup-checked-at","x","--backup-clear-until","x"])
    with pytest.raises(SystemExit) as exc:
        module["main"]()
    assert exc.value.code==2
    assert "standalone start disabled" in capsys.readouterr().err


def test_python_ci_is_hosted_only_preserving_job_and_suite():
    root=Path(__file__).parents[1]
    workflow=(root/".github/workflows/python-tests.yml").read_text()
    assert "  tests:" in workflow and "runs-on: ubuntu-latest" in workflow
    assert "self-hosted" not in workflow and "RUNNER_STATUS_TOKEN" not in workflow
    assert 'python -I tools/bootstrap_python.py --profile dev --venv "$RUNNER_TEMP/arena-python-venv"' in workflow
    assert '"$RUNNER_TEMP/arena-python-venv/bin/python" -m pytest -q tests' in workflow
    assert "actions/checkout@v7" in workflow and "actions/setup-python@v7" in workflow
    for name in ("android-worker-apk.yml","worker-android-trusted-release.yml"):
        text=(root/".github/workflows"/name).read_text()
        assert all(line.strip()=="runs-on: ubuntu-24.04"
                   for line in text.splitlines() if line.strip().startswith("runs-on:"))
