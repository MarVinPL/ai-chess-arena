"""B9.9: observational recovery only, with existing synthetic schemas."""
import json
import sqlite3
from contextlib import closing

import pytest
import tournament_checkpoint

from assignment_admission_fixture import FIXTURE_SELECTOR
from remote_worker_inference_delivery import WorkerInferenceDelivery
from remote_worker_job_binding import BoundWorkerResults
from remote_worker_recovery_report import inspect_recovery_snapshot, inspect_unresolved_jobs
from remote_worker_result_journal import WorkerResultJournal
from remote_worker_update_pause import WorkerUpdatePause
from test_assignment_admission_v3 import assignment_fixture
from test_assignment_admission_history_finalization import prepare_terminal, finalize
from test_worker_phone_move_provider import initialize_arena_checkpoint, next_arena_checkpoint
from test_remote_worker_job_binding import setup_game


def initialize_existing_consumers(path, clock):
    # Fixture setup only, not part of report or recovery.
    BoundWorkerResults(path, clock=clock)
    WorkerUpdatePause(path, clock=clock)


def active(tmp_path):
    path, delivery, worker, job = assignment_fixture(tmp_path)
    initialize_arena_checkpoint(path)
    initialize_existing_consumers(path, delivery.clock)
    delivery.assign_from_arena(worker, job, admission=FIXTURE_SELECTOR)
    return path, delivery, worker, job


def pending(tmp_path, version=1):
    values = prepare_terminal(tmp_path, version)
    initialize_existing_consumers(values[0], values[1].clock)
    return values


def report(path):
    return inspect_recovery_snapshot(path, clock=lambda: 1000)


def one(path, job):
    result = report(path)
    assert result['action'] == 'HOLD'
    return next(row for row in result['jobs'] if row['job_id'] == job['job_id'])


def sql(path, statement, params=()):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(statement, params)


def test_R01_active_assignment_without_result(tmp_path):
    path, _, _, job = active(tmp_path)
    result = report(path)
    assert result['status'] == 'OBSERVED' and not result['gaps']
    assert one(path, job)['classification'] == 'UNRESOLVED'


def test_R02_result_before_finalization(tmp_path):
    path, delivery, worker, job, old, _, _ = pending(tmp_path)
    assert one(path, job)['classification'] == 'PENDING_REVIEW'
    assert delivery.jobs.state(worker) == 'running'
    assert tournament_checkpoint.load(path, 1) == old


def test_R03_legacy_report_shape_preserved(tmp_path):
    path, journal, _, sha = setup_game(tmp_path)
    WorkerInferenceDelivery(path)
    WorkerUpdatePause(path)
    journal.assign_bound('worker_12345678', 'job_12345678', tournament_id=1,
                         pairing_id=7, expected_sha256=sha, timeout_seconds=90)
    journal.stage_validated('worker_12345678', 'job_12345678',
                            {'job_id': 'job_12345678', 'uci': 'e2e4'})
    legacy = inspect_unresolved_jobs(path)
    assert legacy[0]['action'] == 'review_staged_result'
    assert report(path)['legacy'] == legacy
    assert report(path)['jobs'] == []


def test_R04_read_only_preserves_entire_database(tmp_path):
    path, _, _, _, _, _, _ = pending(tmp_path, 4)
    before = path.read_bytes()
    with closing(sqlite3.connect(path)) as db:
        schema = db.execute('SELECT * FROM sqlite_schema ORDER BY name').fetchall()
    first = report(path)
    assert report(path) == first
    assert inspect_unresolved_jobs(path) == []
    assert path.read_bytes() == before
    with closing(sqlite3.connect(path)) as db:
        assert db.execute('SELECT * FROM sqlite_schema ORDER BY name').fetchall() == schema
    assert 'lease_token' not in repr(first)


def test_R05_restart_before_commit(tmp_path):
    path, delivery, worker, job, old, _, _ = pending(tmp_path)
    delivery.jobs.recover_after_restart()
    before = path.read_bytes()
    assert one(path, job)['classification'] == 'UNKNOWN'
    assert delivery.jobs.state(worker) == 'unknown'
    assert tournament_checkpoint.load(path, 1) == old
    assert path.read_bytes() == before


def test_R06_restart_after_commit(tmp_path):
    path, delivery, worker, job, _, upcoming, _ = pending(tmp_path)
    finalize(delivery, worker, job, upcoming)
    delivery.jobs.recover_after_restart()
    item = one(path, job)
    assert item['classification'] == 'COMMITTED_HISTORY'
    assert item['checkpoint_status'] == 'MATCH'
    assert item['worker_state'] == 'unknown'
    assert delivery.jobs.state(worker) == 'unknown'


@pytest.mark.parametrize('change,expected', [
    ('advance', 'DIFFERENT_UNVERIFIED'), ('remove', 'ABSENT'), ('corrupt', 'CORRUPT'),
])
def test_R07_later_checkpoint_does_not_prove_chain(tmp_path, change, expected):
    path, delivery, worker, job, _, upcoming, _ = pending(tmp_path)
    finalize(delivery, worker, job, upcoming)
    if change == 'advance':
        following, _ = next_arena_checkpoint(upcoming, 'e7e5')
        tournament_checkpoint.save(path, 1, following)
    elif change == 'remove':
        sql(path, 'DELETE FROM tournament_checkpoints WHERE tournament_id=1')
    else:
        sql(path, 'UPDATE tournament_checkpoints SET sha256=?', ('0'*64,))
    item = one(path, job)
    assert item['checkpoint_status'] == expected
    assert item['classification'] == ('CONFLICT' if change == 'corrupt' else 'COMMITTED_HISTORY')


def test_R08_no_replay_after_report(tmp_path):
    path, delivery, worker, job, _, upcoming, _ = pending(tmp_path)
    finalize(delivery, worker, job, upcoming)
    before = path.read_bytes()
    assert one(path, job)['classification'] == 'COMMITTED_HISTORY'
    journal = WorkerResultJournal(path, clock=delivery.clock)
    assert not journal.apply_atomically(job['job_id'], lambda *_: pytest.fail('must not replay'))
    with pytest.raises(ValueError):
        finalize(delivery, worker, job, upcoming)
    assert path.read_bytes() == before


def test_R09_supported_writers_preserve_history(tmp_path):
    path, delivery, worker, job, _, upcoming, _ = pending(tmp_path)
    finalize(delivery, worker, job, upcoming)
    journal = WorkerResultJournal(path, clock=delivery.clock)
    with closing(sqlite3.connect(path)) as db:
        before = db.execute('SELECT * FROM worker_result_journal WHERE job_id=?',
                            (job['job_id'],)).fetchone()
    assert not journal.stage_validated(worker, job['job_id'], json.loads(before[2]))
    other_worker, other_job = 'worker_other_fixture', 'job_other_fixture'
    journal.assign(other_worker, other_job, timeout_seconds=90)
    assert journal.stage_validated(other_worker, other_job, {'job_id':other_job,'uci':'e2e4'})
    assert journal.apply_atomically(other_job, lambda *_: None)
    assert one(path, job)['classification'] == 'COMMITTED_HISTORY'
    with closing(sqlite3.connect(path)) as db:
        assert db.execute('SELECT * FROM worker_result_journal WHERE job_id=?',
                          (job['job_id'],)).fetchone() == before


def test_R10_corrupt_history_is_conflict(tmp_path):
    path, delivery, worker, job, _, upcoming, _ = pending(tmp_path)
    finalize(delivery, worker, job, upcoming)
    sql(path, "UPDATE worker_result_journal SET admission_history_json='{}'")
    before = path.read_bytes()
    assert one(path, job)['classification'] == 'CONFLICT'
    assert path.read_bytes() == before


def test_R11_job_identity_collision(tmp_path):
    path, _, _, job, _, _, _ = pending(tmp_path)
    sql(path, "UPDATE worker_inference_results SET worker_id='worker_other_fixture'")
    assert one(path, job)['classification'] == 'CONFLICT'


def test_R12_missing_schema_and_missing_file_are_unknown(tmp_path):
    path, _, _, job = active(tmp_path)
    sql(path, 'DROP TABLE worker_inference_results')
    before = path.read_bytes()
    result = report(path)
    assert result['status'] == 'UNKNOWN'
    assert 'worker_inference_results' in result['gaps']
    assert path.read_bytes() == before
    missing = tmp_path / 'not_created.sqlite'
    assert report(missing)['status'] == 'UNKNOWN'
    assert not missing.exists()


def test_R13_pending_stop_not_ack(tmp_path):
    path, delivery, worker, job, _, _, _ = pending(tmp_path)
    pause = WorkerUpdatePause(path, clock=delivery.clock)
    pause.request(worker, job['job_id'])
    before = path.read_bytes()
    result = report(path)
    assert result['stop'][0]['ack_status'] == 'REQUESTED'
    assert result['stop'][0]['classification'] == 'STOP_RECONCILIATION_REQUIRED'
    assert path.read_bytes() == before


def test_R14_existing_ack_after_restart_is_not_current_stop_proof(tmp_path):
    path, delivery, worker, job, _, _, _ = pending(tmp_path)
    pause = WorkerUpdatePause(path, clock=delivery.clock)
    request = pause.request(worker, job['job_id'])
    pause.acknowledge(worker, job['job_id'], request,
                      worker_stopped=True, checkpoint_verified=True)
    delivery.jobs.recover_after_restart()
    before = path.read_bytes()
    item = report(path)['stop'][0]
    assert item['ack_status'] == 'ACK_RECORDED_UNVERIFIED'
    assert item['action'] == 'HOLD'
    assert delivery.jobs.state(worker) == 'unknown'
    assert path.read_bytes() == before


def test_R15_mismatched_fenced_ack_is_conflict(tmp_path):
    path, delivery, worker, job, _, _, result = pending(tmp_path, 4)
    pause = WorkerUpdatePause(path, clock=delivery.clock)
    pause.request(worker, job['job_id'])
    sql(path, "UPDATE worker_update_pause_requests SET phase='acknowledged',acknowledged_at=1000,stop_lease_sha256=?", ('0'*64,))
    snapshot = report(path)
    assert snapshot['stop'][0]['ack_status'] == 'CONFLICT'
    assert result['lease_token'] not in repr(snapshot)
    assert delivery.jobs.state(worker) == 'running'


def test_R16_existing_resume_and_hold_are_preserved(tmp_path):
    path, delivery, worker, job, _, _, _ = pending(tmp_path)
    pause = WorkerUpdatePause(path, clock=delivery.clock)
    request = pause.request(worker, job['job_id'])
    pause.acknowledge(worker, job['job_id'], request,
                      worker_stopped=True, checkpoint_verified=True)
    checkpoint = {'schema_version':1,'job_id':job['job_id'],'resume_mode':'restart','payload':{}}
    # Synthetic existing trusted API fixture; the report itself does not call it.
    pause.finalize_verified_pause(worker, job['job_id'], request, hold_token='a'*64,
                                  checkpoint=checkpoint, worker_stopped_verified=True,
                                  checkpoint_verifier=lambda _: True)
    before = path.read_bytes()
    observed = report(path)
    assert observed['stop'][0]['resume_present']
    assert observed['stop'][0]['ack_status'] == 'ACK_RECORDED_UNVERIFIED'
    assert {'worker_id':worker,'source':'worker_update_holds','action':'HOLD'} in observed['worker_holds']
    assert delivery.jobs.state(worker) == 'unknown'
    assert 'a'*64 not in repr(observed)
    assert path.read_bytes() == before


def test_R12_missing_obligation_inventory_cannot_qualify_terminal_history(tmp_path):
    path, delivery, worker, job, _, upcoming, _ = pending(tmp_path)
    finalize(delivery, worker, job, upcoming)
    sql(path, 'DROP TABLE worker_inference_assignments')
    observed = report(path)
    assert observed['status'] == 'UNKNOWN'
    assert one(path, job)['classification'] == 'UNKNOWN'


def test_R11_foreign_safety_owner_is_visible(tmp_path):
    path, _, worker, job, _, _, _ = pending(tmp_path)
    sql(path, "INSERT INTO worker_job_safety VALUES (?,?,'running',1060,1000)",
        ('worker_other_fixture', job['job_id']))
    observed = report(path)
    assert observed['status'] == 'UNKNOWN'
    assert any(row['reason'] == 'orphan_safety_state' and row['worker_id'] != worker
               for row in observed['jobs'])


def test_R15_mismatched_supervisor_proof_is_visible(tmp_path):
    import hashlib
    path, delivery, worker, job, _, _, result = pending(tmp_path, 4)
    pause = WorkerUpdatePause(path, clock=delivery.clock)
    request = pause.request(worker, job['job_id'])
    lease = hashlib.sha256(result['lease_token'].encode()).hexdigest()
    # Synthetic existing proof row only; no new observation is authorized.
    sql(path, """INSERT INTO worker_native_stop_pending_proofs
        (lease_sha256,request_id,checkpoint_sha256,signature,evidence_event)
        VALUES (?,?,?,?,'terminated')""", (lease, '0'*32 if request != '0'*32 else '1'*32, 'b'*64, b'fixture'))
    before = path.read_bytes()
    item = report(path)['stop'][0]
    assert item['ack_status'] == 'CONFLICT'
    assert item['pending_proof_present']
    assert path.read_bytes() == before
