"""ADM-C local receipt/cadence regression; only synthetic fixtures."""
from hashlib import sha256
from pathlib import Path
import pytest
from build_admission import CheckpointCadence, canonical
from build_unit_entry import monitor
from test_android_shared_admission import shared
from test_android_build_launcher import INV

def terminal(shared):
    launcher,store,backend,wire,adapter,config,start=shared
    record=start()
    backend.observation=dict(unit=record["unit"],invocation=INV,binding="Arena Android build "+record["handoff"],
                             active=False,empty=True,result="success",exit=0)
    assert launcher.recover()["state"]=="SUCCESS"
    return launcher.finalize_shared(adapter,record["attempt"],"a"*64)

def proof(record):
    s=record["shared_admission"]
    lease=s["lease"]
    return dict(reservation_id=lease["reservation_id"],generation=lease["fencing_generation"],
                identity_sha256=sha256(canonical(s["identity"])).hexdigest(),
                receipt_sha256="b"*64,evidence_sha256="a"*64,local_outcome="success",
                released_revision=lease["revision"]+1,released_boot_id="c"*32,
                terminal_observation_sha256="d"*64)

def test_exact_receipt_opens_new_attempt_without_changing_outcome(shared):
    launcher,store,backend,wire,adapter,config,start=shared
    final=terminal(shared)
    adapter.transport=lambda raw:{"schema":1,"code":"STALE_GENERATION"}
    assert launcher.reconcile_shared_release(adapter,final["attempt"])==final
    with pytest.raises(RuntimeError):start()
    p=proof(final)
    adapter.transport=lambda raw:{"schema":1,"code":"RELEASED","receipt":p}
    released=launcher.reconcile_shared_release(adapter,final["attempt"])
    assert released["state"]=="SUCCESS"
    assert released["shared_admission"]["phase"]=="RELEASED"
    assert store.read()==released
    adapter.transport=wire
    assert start()["attempt"]!=final["attempt"]

@pytest.mark.parametrize("changes",[{"generation":2},{"identity_sha256":"0"*64},
    {"released_revision":1},{"receipt_sha256":None},{"evidence_sha256":"f"*64},
    {"local_outcome":"unknown"},{"released_boot_id":"x"}])
def test_bad_receipt_keeps_exact_local_state(shared,changes):
    launcher,store,backend,wire,adapter,config,start=shared
    final=terminal(shared)
    adapter.transport=lambda raw:{"schema":1,"code":"RELEASED","receipt":dict(proof(final),**changes)}
    with pytest.raises(ValueError):launcher.reconcile_shared_release(adapter,final["attempt"])
    assert store.read()==final
    with pytest.raises(RuntimeError):start()

def test_receipt_not_accepted_while_local_running(shared):
    launcher,store,backend,wire,adapter,config,start=shared
    record=start()
    with pytest.raises(RuntimeError):launcher.reconcile_shared_release(adapter,record["attempt"])

def test_cadence_at_four_seconds_and_force_at_boundary():
    tick=[0];calls=[]
    gate=CheckpointCadence(lambda:calls.append(tick[0]) or True,lambda:tick[0])
    for n in (0,1,2,3,4,5,6,7,8):
        tick[0]=n
        assert gate.allowed()
    assert calls==[0,4,8]
    assert gate.allowed(force=True)
    assert calls==[0,4,8,8]

def test_cadence_unknown_clock_gap_and_failure_sticky():
    for value in (float("nan"),-1,6):
        tick=[0];g=CheckpointCadence(lambda:True,lambda:tick[0])
        assert g.allowed()
        tick[0]=value
        assert not g.allowed()
        tick[0]=0
        assert not g.allowed(force=True)

def test_monitor_phase_boundaries_never_reuse_checkpoint():
    calls=[];spawns=[]
    class Done:
        def poll(self):return 0
    def spawn(argv,**kw):
        spawns.append(argv)
        return Done()
    def allow():
        calls.append(1)
        return len(calls)==1
    assert monitor([("first",),("second",)],root=Path("/tmp"),env={},check=lambda:None,
                   spawn=spawn,checkpoint_clock=lambda:0,admission_check=allow)==70
    assert spawns==[("first",)]
    assert len(calls)==2
