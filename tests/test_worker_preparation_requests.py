"""#830 variant A: the phone starts ("Pobierz") and reports GGUF preparation.

Worker reports are recorded separately from independent cleanup evidence;
reconcile() and its observer contract stay unchanged.
"""
import json
import sqlite3
from contextlib import closing

import pytest

import league
from remote_worker_inference_delivery import WorkerInferenceDelivery
from remote_worker_jobs import DurableWorkerJobs
from remote_worker_resource_reservations import (
    NATIVE_PREPARATION_MAX_BYTES, WorkerPreparationRequests, WorkerResourceReservations,
)
from remote_worker_tokens import WorkerTokenStore

W = 'worker_12345678'
ART = dict(model_id=1, version_id=2, decision_id=3, repo_id='test/model',
           revision='b' * 40, source_path='model.gguf', sha256='a' * 64,
           size_bytes=1234, license='mit', scope='PURE_AI')


def seed_admitted(path, artifact=ART, *, name='Small model'):
    model = (artifact['model_id'], artifact['repo_id'], artifact['revision'])
    source = f"https://huggingface.co/{artifact['repo_id']}"
    metadata = {key: artifact[key] for key in ('repo_id', 'revision', 'source_path')}
    metadata['download_url'] = f"{source}/resolve/{artifact['revision']}/{artifact['source_path']}"
    snapshot = json.dumps({
        **{key: artifact[key] for key in ('model_id', 'repo_id', 'revision', 'license')},
        'status': 'eligible', 'admission_scope': [artifact['scope']],
        'artifact_pin': {key: artifact[key] for key in ('version_id', 'source_path', 'sha256', 'size_bytes')},
    })
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("INSERT INTO league_models(id,name,created_at) VALUES(?,?,'test')",
                   (artifact['model_id'], name))
        db.execute("""INSERT INTO model_versions(id,model_id,version_key,sha256,size_bytes,source,
            license,license_verified,metadata_json,created_at) VALUES (?,?,'q4',?,?,?,'mit',1,?,'test')""",
                   (artifact['version_id'], artifact['model_id'], artifact['sha256'],
                    artifact['size_bytes'], source, json.dumps(metadata)))
        db.execute("""INSERT INTO model_admission_decisions
            (model_id,status,actor,decided_at,repo_id,revision,snapshot_json)
            VALUES (?,'admitted','arena','test',?,?,?)""", (*model, snapshot))
        db.execute("""INSERT INTO model_admission_history
            (id,model_id,event,actor,occurred_at,repo_id,revision,snapshot_json)
            VALUES (?,?,'admitted','arena','test',?,?,?)""", (artifact['decision_id'], *model, snapshot))


@pytest.fixture
def env(tmp_path, monkeypatch):
    path = tmp_path / 'arena.sqlite'
    monkeypatch.setattr(league, 'DB', path)
    league.init()
    now = [100.0]
    clock = lambda: now[0]
    token = WorkerTokenStore(path, clock=clock).issue(W)
    DurableWorkerJobs(path, clock=clock)
    seed_admitted(path)
    requests = WorkerPreparationRequests(path, clock=clock)
    return path, now, token, requests


def rows(path, sql):
    with closing(sqlite3.connect(path)) as db:
        return db.execute(sql).fetchall()


def test_lists_only_admitted_small_single_gguf(env):
    path, now, token, requests = env
    seed_admitted(path, dict(ART, model_id=5, version_id=6, decision_id=7, sha256='c' * 64,
                             size_bytes=NATIVE_PREPARATION_MAX_BYTES + 1), name='Too big')
    listed = requests.models(W, machine_token=token)
    assert listed['max_size_bytes'] == 16 * 1024**3
    assert [(m['model_id'], m['version_id'], m['sha256'], m['size_bytes'])
            for m in listed['models']] == [(1, 2, 'a' * 64, 1234)]
    with pytest.raises(PermissionError):
        requests.models(W, machine_token='wrong-token-' + 'x' * 40)


def test_request_reserves_and_phone_reports_prepared(env):
    path, now, token, requests = env
    snapshot = requests.request(W, 1, 2, machine_token=token)
    assert snapshot['state'] == 'resource_reserved' and snapshot['purpose'] == 'prepare_gguf'
    assert snapshot['artifact'] == ART
    assert snapshot['expires_at_unix_ms'] - snapshot['checked_at_unix_ms'] == 900_000
    rid = snapshot['reservation_id']
    jobs = DurableWorkerJobs(path, clock=requests.clock)
    assert jobs.state(W) == 'unknown'  # the hold blocks every assignment
    # Asking again with the same credential resumes the same hold (#854).
    assert requests.request(W, 1, 2, machine_token=token)['reservation_id'] == rid
    with pytest.raises(ValueError, match='mismatch'):
        requests.complete(W, rid, 'prepared', 'd' * 64, 1234, machine_token=token)
    with pytest.raises(ValueError):
        requests.complete(W, 'e' * 64, 'prepared', 'a' * 64, 1234, machine_token=token)
    now[0] += 600
    assert requests.complete(W, rid, 'prepared', 'a' * 64, 1234, machine_token=token) == {
        'state': 'released', 'outcome': 'prepared'}
    assert rows(path, 'SELECT count(*) FROM worker_resource_reservations') == [(0,)]
    assert rows(path, 'SELECT outcome,actor FROM worker_resource_worker_reports') == [('prepared', 'worker')]
    # Never forged as independent cleanup evidence.
    assert rows(path, 'SELECT count(*) FROM worker_resource_cleanup_evidence') == [(0,)]
    assert jobs.state(W) == 'idle_confirmed'
    # The phone must announce the new model; then it is selectable for v4.
    delivery = WorkerInferenceDelivery(path, clock=requests.clock)
    assert delivery.register_local_ready(W, 'a' * 64, 4, machine_token=token) == 'ready'
    with pytest.raises(ValueError):
        requests.complete(W, rid, 'prepared', 'a' * 64, 1234, machine_token=token)


def test_app_killed_mid_download_resumes_or_replaces_its_own_hold(env):
    path, now, token, requests = env
    rid = requests.request(W, 1, 2, machine_token=token)['reservation_id']
    now[0] += 300  # no heartbeat since the app died
    assert requests.request(W, 1, 2, machine_token=token)['reservation_id'] == rid
    now[0] += 900  # the hold has expired
    fresh = requests.request(W, 1, 2, machine_token=token)['reservation_id']
    assert fresh != rid
    assert rows(path, 'SELECT reservation_id,outcome FROM worker_resource_worker_reports') == [(rid, 'failed')]
    assert rows(path, 'SELECT reservation_id FROM worker_resource_reservations') == [(fresh,)]


def test_another_credential_or_model_cannot_take_over_a_hold(env):
    path, now, token, requests = env
    seed_admitted(path, dict(ART, model_id=5, version_id=6, decision_id=7, sha256='c' * 64), name='Other')
    rid = requests.request(W, 1, 2, machine_token=token)['reservation_id']
    with pytest.raises(ValueError):
        requests.request(W, 5, 6, machine_token=token)  # still unexpired, another file
    now[0] += 1000
    rotated = WorkerTokenStore(path, clock=requests.clock).issue(W)
    with pytest.raises(ValueError):
        requests.request(W, 1, 2, machine_token=rotated)
    assert rows(path, 'SELECT reservation_id FROM worker_resource_reservations') == [(rid,)]


def test_failed_report_releases_without_artifact(env):
    path, now, token, requests = env
    rid = requests.request(W, 1, 2, machine_token=token)['reservation_id']
    with pytest.raises(ValueError):
        requests.complete(W, rid, 'failed', 'a' * 64, 1234, machine_token=token)
    assert requests.complete(W, rid, 'failed', None, None, machine_token=token)['outcome'] == 'failed'
    assert rows(path, 'SELECT outcome FROM worker_resource_worker_reports') == [('failed',)]


def test_other_credential_cannot_complete(env):
    path, now, token, requests = env
    rid = requests.request(W, 1, 2, machine_token=token)['reservation_id']
    rotated = WorkerTokenStore(path, clock=requests.clock).issue(W)
    with pytest.raises(ValueError):
        requests.complete(W, rid, 'prepared', 'a' * 64, 1234, machine_token=rotated)
    with pytest.raises(PermissionError):
        requests.complete(W, rid, 'prepared', 'a' * 64, 1234, machine_token=token)
    assert rows(path, 'SELECT reservation_id FROM worker_resource_reservations') == [(rid,)]


@pytest.mark.parametrize('block', ['running', 'update_hold', 'unknown_admission'])
def test_request_refuses_busy_or_unadmitted(env, block):
    path, now, token, requests = env
    model = (1, 2)
    with closing(sqlite3.connect(path)) as db, db:
        if block == 'running':
            db.execute("INSERT INTO worker_job_safety VALUES (?,?, 'running', 500, 100)", (W, 'job_12345678'))
        elif block == 'update_hold':
            db.execute('INSERT INTO worker_update_holds VALUES (?,?,?,?)', (W, 'd' * 64, 100, 400))
        else:
            model = (1, 99)
    with pytest.raises(ValueError):
        requests.request(W, *model, machine_token=token)
    assert rows(path, 'SELECT count(*) FROM worker_resource_reservations') == [(0,)]


def test_complete_refuses_conflicting_state(env):
    path, now, token, requests = env
    rid = requests.request(W, 1, 2, machine_token=token)['reservation_id']
    with closing(sqlite3.connect(path)) as db, db:
        db.execute('INSERT INTO worker_idle_update_recovery VALUES (?,?)', (W, 100))
    with pytest.raises(ValueError, match='conflicting'):
        requests.complete(W, rid, 'prepared', 'a' * 64, 1234, machine_token=token)
    assert rows(path, 'SELECT reservation_id FROM worker_resource_reservations') == [(rid,)]


def test_admin_release_only_after_expiry(env):
    path, now, token, requests = env
    rid = requests.request(W, 1, 2, machine_token=token)['reservation_id']
    with pytest.raises(ValueError, match='not expired'):
        requests.admin_release_expired(W, actor='arena')
    now[0] += 901
    assert requests.admin_release_expired(W, actor='arena') == {
        'state': 'released', 'outcome': 'admin_released', 'reservation_id': rid}
    assert rows(path, 'SELECT outcome,actor FROM worker_resource_worker_reports') == [
        ('admin_released', 'admin:arena')]
    with pytest.raises(ValueError):
        requests.admin_release_expired(W, actor='arena')
    with pytest.raises(ValueError):
        requests.complete(W, rid, 'failed', None, None, machine_token=token)


def test_reconcile_still_requires_independent_observer(env):
    path, now, token, requests = env
    rid = requests.request(W, 1, 2, machine_token=token)['reservation_id']
    with pytest.raises(ValueError):
        WorkerResourceReservations(path, clock=requests.clock).reconcile(W, rid)


def _updated_phone(path, now, token):
    """An idle phone that just finished an app update and lost its local model stamp."""
    jobs = DurableWorkerJobs(path, clock=lambda: now[0])
    jobs.attest_idle_for_update(W, operator_confirmed=True)
    jobs.reserve_update(W, hold_token='d' * 64, machine_token=token)
    jobs.release_update_hold(W, 'd' * 64)
    assert rows(path, 'SELECT count(*) FROM worker_idle_update_recovery') == [(1,)]
    return jobs


@pytest.mark.parametrize('attested', [False, True])
def test_model_can_be_verified_right_after_an_app_update(env, attested):
    path, now, token, requests = env
    jobs = _updated_phone(path, now, token)
    if attested:  # "Zezwól na aktualizację teraz" pressed in between
        jobs.attest_idle_for_update(W, operator_confirmed=True)
    rid = requests.request(W, 1, 2, machine_token=token)['reservation_id']
    requests.complete(W, rid, 'prepared', 'a' * 64, 1234, machine_token=token)
    assert rows(path, 'SELECT count(*) FROM worker_idle_update_recovery') == [(0,)]
    assert WorkerInferenceDelivery(path, clock=requests.clock).register_local_ready(
        W, 'a' * 64, 4, machine_token=token) == 'ready'


def test_old_update_receipt_proves_nothing(env):
    path, now, token, requests = env
    _updated_phone(path, now, token)
    now[0] += 86401
    with pytest.raises(ValueError):
        requests.request(W, 1, 2, machine_token=token)
    assert rows(path, 'SELECT state FROM worker_job_safety') == [('unknown',)]


def test_receipt_never_hides_a_real_job(env):
    path, now, token, requests = env
    _updated_phone(path, now, token)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE worker_job_safety SET state='running',job_id='job_12345678',deadline=500")
    with pytest.raises(ValueError):
        requests.request(W, 1, 2, machine_token=token)
    assert rows(path, 'SELECT count(*) FROM worker_idle_update_recovery') == [(1,)]
