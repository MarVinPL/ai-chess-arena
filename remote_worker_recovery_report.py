"""Read-only restart reconciliation inventory; never releases a worker."""
from contextlib import closing
import hashlib
import json
import math
import re

import sqlite3
import time
from pathlib import Path

from elimination_chess import board_for_variant
from remote_worker_inference_delivery import _revalidate_assignment_admission
from remote_worker_protocol import FENCED_VERSIONS, validate_job, validate_result
from remote_worker_result_journal import decode_assignment_admission_history


def _open_readonly(db_path):
    # No coordinator constructors, no schema initialization, no database creation.
    db = sqlite3.connect(Path(db_path).resolve().as_uri() + '?mode=ro', uri=True)
    try:
        db.execute('PRAGMA query_only=ON')
        db.execute('BEGIN')
        return db
    except BaseException:
        db.close()
        raise


def inspect_unresolved_jobs(db_path):
    """Preserve the legacy report shape, without initializing storage."""
    with closing(_open_readonly(db_path)) as db:
        return _inspect_legacy(db, time.time())


def _inspect_legacy(db, now):
    rows = db.execute('''SELECT b.job_id,b.worker_id,b.tournament_id,b.pairing_id,
        b.checkpoint_sha256,b.fen,s.state,s.job_id,s.deadline,
        r.state,c.payload_json,c.sha256,
        (r.job_id IS NOT NULL AND r.worker_id IS NOT b.worker_id)
        FROM remote_job_binding b
        LEFT JOIN worker_job_safety s ON s.worker_id=b.worker_id
        LEFT JOIN worker_result_journal r ON r.job_id=b.job_id
        LEFT JOIN tournament_checkpoints c ON c.tournament_id=b.tournament_id
        WHERE r.state='pending_application' OR r.job_id IS NULL
            OR r.worker_id IS NOT b.worker_id
        ORDER BY b.tournament_id,b.job_id''').fetchall()
    report = []
    for job_id, worker, tournament, pairing, digest, fen, state, active_job, deadline, result_state, payload, saved_hash, owner_conflict in rows:
        checkpoint_matches = False
        if payload is not None and saved_hash == digest and hashlib.sha256(payload.encode()).hexdigest() == saved_hash:
            try:
                data = json.loads(payload)
                checkpoint_matches = (data.get('phase') == 'game' and
                    data.get('pairing', {}).get('id') == pairing and data.get('fen') == fen)
            except (ValueError, TypeError, AttributeError):
                pass
        if owner_conflict:
            action = 'manual_result_owner_conflict'
        elif result_state == 'pending_application':
            action = 'review_staged_result' if checkpoint_matches else 'manual_checkpoint_conflict'
        elif not checkpoint_matches:
            action = 'manual_checkpoint_conflict'
        elif state == 'running' and active_job == job_id and deadline is not None and deadline > now:
            action = 'wait_for_worker'
        else:
            action = 'manual_reconciliation'
        report.append({'job_id': job_id, 'worker_id': worker,
                       'tournament_id': tournament, 'pairing_id': pairing,
                       'worker_state': state or 'missing',
                       'result_state': result_state or 'not_staged',
                       'checkpoint_matches': checkpoint_matches,
                       'action': action})
    return report


def _digest(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def _is_digest(value):
    return isinstance(value, str) and len(value) == 64 and all(
        ch in '0123456789abcdef' for ch in value)


def _rows(db, table, columns, gaps):
    """Internal fixed inventory, never create missing tables."""
    try:
        return [dict(zip(columns.split(','), row)) for row in
                db.execute(f'SELECT {columns} FROM {table}')]
    except sqlite3.Error:
        gaps.append(table)
        return []


def _checkpoint_status(checkpoints, tournament_id, expected):
    row = checkpoints.get(tournament_id)
    if row is None:
        return 'ABSENT'
    try:
        if _digest(row['payload_json']) != row['sha256']:
            return 'CORRUPT'
        if type(json.loads(row['payload_json'])) is not dict:
            return 'CORRUPT'
    except (ValueError, TypeError, AttributeError):
        return 'CORRUPT'
    return 'MATCH' if row['sha256'] == expected else 'DIFFERENT_UNVERIFIED'


def _stop_status(pause, resume, report, receipts, handoff, assignment):
    """Compare persisted identities, not a proof of current physical STOP."""
    if pause is None:
        return 'CONFLICT' if resume or report or handoff else 'ABSENT'
    try:
        key = (pause['worker_id'], pause['job_id'], pause['request_id'])
        if (pause['phase'] not in ('requested', 'acknowledged')
                or not isinstance(key[2], str) or not re.fullmatch(r'[a-f0-9]{32}', key[2])):
            return 'CONFLICT'
        if (pause['phase'] == 'acknowledged' and
                (type(pause['acknowledged_at']) not in (int, float)
                 or not math.isfinite(pause['acknowledged_at']))):
            return 'CONFLICT'
        lease = pause['stop_lease_sha256']
        ack = pause['ack_checkpoint_sha256']
        if assignment is not None:
            job = validate_job(json.loads(assignment['job_json']))
            expected = _digest(job['lease_token']) if job['version'] in FENCED_VERSIONS else None
            if job['job_id'] != pause['job_id'] or lease != expected:
                return 'CONFLICT'
        if lease is not None:
            if not _is_digest(lease):
                return 'CONFLICT'
            if report is not None and (report['worker_id'], report['job_id'],
                    report['request_id'], report['lease_sha256']) != (*key, lease):
                return 'CONFLICT'
            if handoff is not None and (handoff['worker_id'], handoff['job_id'],
                    handoff['lease_sha256']) != (key[0], key[1], lease):
                return 'CONFLICT'
            if pause['phase'] == 'requested' and (ack is not None or pause['acknowledged_at'] is not None):
                return 'CONFLICT'
            if pause['phase'] == 'acknowledged':
                if report is None or not _is_digest(ack) or (*key, lease) not in receipts:
                    return 'UNVERIFIED'
        elif ack is not None or report is not None or handoff is not None:
            return 'CONFLICT'
        if resume is not None:
            if (pause['phase'] != 'acknowledged'
                    or (resume['worker_id'], resume['job_id'], resume['request_id']) != key
                    or _digest(resume['checkpoint_json']) != resume['checkpoint_sha256']
                    or (lease is not None and ack != resume['checkpoint_sha256'])):
                return 'CONFLICT'
            data = json.loads(resume['checkpoint_json'])
            if type(data) is not dict or data.get('job_id') != key[1]:
                return 'CONFLICT'
        return 'ACK_RECORDED_UNVERIFIED' if pause['phase'] == 'acknowledged' else 'REQUESTED'
    except (ValueError, TypeError, KeyError, AttributeError):
        return 'CONFLICT'


def inspect_recovery_snapshot(db_path, *, clock=time.time):
    """Q1-Q4 observational inventory. Never authorize, reconcile or release.

    Legacy report remains available through inspect_unresolved_jobs. The full
    report explicitly reports missing inventories and never claims readiness.
    """
    gaps = []
    try:
        with closing(_open_readonly(db_path)) as db:
            return _inspect_recovery_snapshot(db, clock(), gaps)
    except (sqlite3.Error, OSError, ValueError, TypeError, OverflowError):
        return {'status': 'UNKNOWN', 'gaps': sorted(set(gaps + ['snapshot'])),
                'legacy': [], 'jobs': [], 'stop': [], 'worker_holds': [],
                'action': 'HOLD'}


def _inspect_recovery_snapshot(db, now, gaps):
    # All reads share the same transaction. No raw job, receipt, checkpoint,
    # credential, signature or hold capability is returned to the caller.
    assignments = _rows(db, 'worker_inference_assignments',
        'worker_id,job_id,job_json,admission_json,stop_tournament_id,stop_pairing_id,stop_predecessor_sha256', gaps)
    results = _rows(db, 'worker_inference_results', 'worker_id,job_id,result_json', gaps)
    journal = _rows(db, 'worker_result_journal',
        'worker_id,job_id,result_json,state,admission_history_json', gaps)
    safety = {r['worker_id']: r for r in _rows(db, 'worker_job_safety',
        'worker_id,job_id,state,deadline', gaps)}
    checkpoints = {r['tournament_id']: r for r in _rows(db, 'tournament_checkpoints',
        'tournament_id,payload_json,sha256', gaps)}
    base_tables = {r[0] for r in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
    legacy = []
    if 'remote_job_binding' in base_tables:
        try:
            legacy = _inspect_legacy(db, now)
        except (sqlite3.Error, ValueError, TypeError, AttributeError):
            gaps.append('legacy_report')
    else:
        gaps.append('remote_job_binding')
    pauses = _rows(db, 'worker_update_pause_requests',
        'worker_id,job_id,request_id,phase,acknowledged_at,stop_lease_sha256,ack_checkpoint_sha256', gaps)
    resumes = _rows(db, 'worker_update_resume',
        'worker_id,job_id,request_id,checkpoint_json,checkpoint_sha256', gaps)
    reports = _rows(db, 'worker_native_stop_reports',
        'worker_id,job_id,request_id,lease_sha256', gaps)
    handoffs = _rows(db, 'worker_native_stop_handoffs',
        'worker_id,job_id,lease_sha256', gaps)
    receipts = {tuple(r[k] for k in ('worker_id','job_id','request_id','lease_sha256'))
        for r in _rows(db, 'worker_native_stop_receipts',
                       'worker_id,job_id,request_id,lease_sha256', gaps)}
    # Pending proof/execution observations are not themselves a STOP ACK.
    executions = _rows(db, 'worker_native_stop_executions',
        'worker_id,job_id,lease_sha256,request_id,checkpoint_sha256,termination_evidence_event', gaps)
    proofs = _rows(db, 'worker_native_stop_pending_proofs',
        'lease_sha256,request_id,checkpoint_sha256', gaps)
    worker_holds = []
    for table in ('worker_update_holds', 'worker_model_maintenance_holds',
                  'worker_resource_reservations', 'worker_journal_init_fences',
                  'worker_idle_update_recovery'):
        worker_holds.extend({'worker_id': r['worker_id'], 'source': table, 'action': 'HOLD'}
                            for r in _rows(db, table, 'worker_id', gaps))

    by_assignment = {r['job_id']: r for r in assignments}
    by_result = {r['job_id']: r for r in results}
    by_journal = {r['job_id']: r for r in journal}
    legacy_owners = ({r['job_id']: r['worker_id'] for r in
                      _rows(db, 'remote_job_binding', 'job_id,worker_id', gaps)}
                     if 'remote_job_binding' in base_tables else {})
    legacy_ids = set(legacy_owners)
    jobs = []
    for job_id in sorted(set(by_assignment) | set(by_result) | set(by_journal), key=str):
        a, r, h = by_assignment.get(job_id), by_result.get(job_id), by_journal.get(job_id)
        # Ordinary legacy journal rows are reported by the original report;
        # never reclassify them as successfully finalized phone assignments.
        if a is None and r is None and h is not None and h['admission_history_json'] is None:
            if job_id in legacy_ids:
                if h['worker_id'] != legacy_owners[job_id]:
                    jobs.append({'job_id': job_id, 'worker_id': legacy_owners[job_id],
                                 'classification': 'CONFLICT', 'reason': 'legacy_result_owner_mismatch',
                                 'checkpoint_status': 'UNVERIFIED', 'action': 'HOLD'})
                continue
            jobs.append({'job_id': job_id, 'worker_id': h['worker_id'],
                         'classification': 'UNKNOWN', 'reason': 'legacy_or_unbound_journal',
                         'checkpoint_status': 'UNVERIFIED', 'action': 'HOLD'})
            continue
        owner = (a or r or h)['worker_id']
        state = safety.get(owner)
        item = {'job_id': job_id, 'worker_id': owner,
                'worker_state': state['state'] if state else 'missing',
                'checkpoint_status': 'UNVERIFIED', 'classification': 'UNKNOWN',
                'reason': 'unverified', 'action': 'HOLD'}
        if any(x['worker_id'] != owner for x in (a, r, h) if x is not None) or (
                h is not None and (a is not None or r is not None)) or job_id in legacy_ids:
            item.update(classification='CONFLICT', reason='job_identity_collision')
        elif h is not None:
            try:
                evidence = decode_assignment_admission_history(h['admission_history_json'],
                    job_id=job_id, worker_id=owner, result_json=h['result_json'], state=h['state'])
                if evidence is None:
                    raise ValueError('Missing history')
                cp = evidence['checkpoint']
                status = ('UNVERIFIED' if 'tournament_checkpoints' in gaps else
                          _checkpoint_status(checkpoints, cp['tournament_id'], cp['successor_sha256']))
                item.update(checkpoint_status=status, tournament_id=cp['tournament_id'],
                            pairing_id=cp['pairing_id'], classification='COMMITTED_HISTORY',
                            reason='historical_evidence_only')
                if status == 'MATCH':
                    current = json.loads(checkpoints[cp['tournament_id']]['payload_json'])
                    moves = current.get('moves')
                    if (current.get('tournament_id') != cp['tournament_id']
                            or current.get('pairing', {}).get('id') != cp['pairing_id']
                            or not isinstance(moves, list) or len(moves) != cp['ply']
                            or not moves or moves[-1].get('uci') != json.loads(h['result_json'])['uci']):
                        status = 'CORRUPT'
                        item['checkpoint_status'] = status
                if status == 'CORRUPT' or (state and state['state'] == 'running' and state['job_id'] == job_id):
                    item.update(classification='CONFLICT', reason='history_current_state_conflict')
            except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
                item.update(classification='CONFLICT', reason='invalid_history')
        elif a is None:
            item.update(classification='CONFLICT', reason='orphan_result')
        else:
            try:
                job = validate_job(json.loads(a['job_json']))
                if job['job_id'] != job_id:
                    raise ValueError('Job mismatch')
                if r:
                    validate_result(json.loads(r['result_json']), job,
                                    board_for_variant(job['fen'], job.get('variant', 'standard')))
                _revalidate_assignment_admission(db, a['admission_json'], model_sha256=job['model_sha256'])
                binding = (a['stop_tournament_id'], a['stop_pairing_id'], a['stop_predecessor_sha256'])
                if any(value is not None for value in binding):
                    if any(value is None for value in binding):
                        raise ValueError('Incomplete checkpoint binding')
                    cpstatus = _checkpoint_status(checkpoints, binding[0], binding[2])
                    item['checkpoint_status'] = cpstatus
                    if cpstatus != 'MATCH':
                        raise ValueError('Checkpoint mismatch')
                    cp = json.loads(checkpoints[binding[0]]['payload_json'])
                    if cp.get('pairing', {}).get('id') != binding[1] or cp.get('fen') != job['fen']:
                        raise ValueError('Checkpoint identity mismatch')
                live = (state and state['state'] == 'running' and state['job_id'] == job_id
                        and type(state['deadline']) in (int, float)
                        and math.isfinite(state['deadline']) and state['deadline'] > now)
                item.update(classification=('PENDING_REVIEW' if r else 'UNRESOLVED') if live else 'UNKNOWN',
                            reason='result_not_applied' if r and live else
                                   'active_assignment' if live else 'lease_not_verified')
            except (ValueError, TypeError, KeyError, AttributeError, sqlite3.Error, OverflowError):
                item.update(classification='UNKNOWN', reason='assignment_evidence_unverified')
        jobs.append(item)

    # A safety row for a job owned by another worker is not accounted for.
    known_owners = dict(legacy_owners)
    for source in (by_assignment, by_result, by_journal):
        for job, row in source.items():
            known_owners.setdefault(job, row['worker_id'])
    for worker_id, state in sorted(safety.items(), key=lambda entry: str(entry[0])):
        if state['job_id'] is not None and known_owners.get(state['job_id']) != worker_id:
            jobs.append({'job_id': state['job_id'], 'worker_id': worker_id,
                         'worker_state': state['state'], 'checkpoint_status': 'UNVERIFIED',
                         'classification': 'UNKNOWN', 'reason': 'orphan_safety_state', 'action': 'HOLD'})

    def index(rows):
        return {(r['worker_id'], r['job_id']): r for r in rows}

    pmap, smap, rmap, hmap = map(index, (pauses, resumes, reports, handoffs))
    stop = []
    represented_generations = set()
    executions_by_lease = {r['lease_sha256']: r for r in executions}
    proofs_by_lease = {r['lease_sha256']: r for r in proofs}
    for key in sorted(set(pmap) | set(smap) | set(rmap) | set(hmap), key=str):
        a = by_assignment.get(key[1])
        status = _stop_status(pmap.get(key), smap.get(key), rmap.get(key),
                              receipts, hmap.get(key), a)
        if a is not None and a['worker_id'] != key[0]:
            status = 'CONFLICT'
        pause, handoff, native_report = pmap.get(key), hmap.get(key), rmap.get(key)
        lease = (pause['stop_lease_sha256'] if pause else
                 handoff['lease_sha256'] if handoff else
                 native_report['lease_sha256'] if native_report else None)
        represented_generations.add((*key, lease))
        execution = executions_by_lease.get(lease)
        proof = proofs_by_lease.get(lease)
        if execution and (execution['worker_id'], execution['job_id']) != key:
            status = 'CONFLICT'
        if pause and proof and (proof['request_id'] != pause['request_id']
                or (pause['phase'] == 'acknowledged' and
                    proof['checkpoint_sha256'] != pause['ack_checkpoint_sha256'])):
            status = 'CONFLICT'
        if pause and execution and execution['request_id'] is not None and (
                execution['request_id'] != pause['request_id'] or
                (pause['phase'] == 'acknowledged' and
                 execution['checkpoint_sha256'] != pause['ack_checkpoint_sha256'])):
            status = 'CONFLICT'
        stop.append({'worker_id': key[0], 'job_id': key[1],
                     'classification': 'STOP_RECONCILIATION_REQUIRED',
                     'ack_status': status, 'resume_present': key in smap,
                     'lease_sha256': lease,
                     'native_execution_present': execution is not None,
                     'pending_proof_present': proof is not None, 'action': 'HOLD'})
    # The same worker/job can have several persisted generations. A row for
    # one lease never covers a different lease. Retain each unresolved identity
    # separately, even if a current pause/report/handoff already exists.
    def append_unverified_generation(worker, job, lease):
        identity = (worker, job, lease)
        if identity in represented_generations:
            return
        represented_generations.add(identity)
        execution = executions_by_lease.get(lease)
        stop.append({'worker_id': worker, 'job_id': job,
                     'lease_sha256': lease,
                     'classification': 'STOP_RECONCILIATION_REQUIRED',
                     'ack_status': 'UNVERIFIED', 'resume_present': False,
                     'native_execution_present': execution is not None,
                     'pending_proof_present': lease in proofs_by_lease,
                     'action': 'HOLD'})

    for native in sorted(reports + handoffs,
                         key=lambda r: (r['worker_id'], r['job_id'], r['lease_sha256'])):
        append_unverified_generation(native['worker_id'], native['job_id'], native['lease_sha256'])
    for execution in sorted(executions, key=lambda r: r['lease_sha256']):
        if (execution['lease_sha256'] in proofs_by_lease
                or execution['termination_evidence_event'] is None):
            append_unverified_generation(execution['worker_id'], execution['job_id'],
                                         execution['lease_sha256'])
    orphan_proofs = set(proofs_by_lease) - set(executions_by_lease)
    if orphan_proofs:
        gaps.append('orphan_native_stop_proof')
        # A proof without an execution owner is a gap, not evidence that the
        # current worker/job owns it. Preserve an unbound generation marker.
        represented_leases = {identity[2] for identity in represented_generations}
        for lease in sorted(orphan_proofs - represented_leases):
            append_unverified_generation(None, None, lease)

    # Missing inventory cannot qualify terminal completion even if an isolated
    # historical row has a well-formed checksum.
    critical = {'worker_inference_assignments', 'worker_inference_results',
                'worker_result_journal', 'worker_job_safety', 'tournament_checkpoints'}
    if critical.intersection(gaps):
        for item in jobs:
            if item['classification'] in ('COMMITTED_HISTORY', 'PENDING_REVIEW', 'UNRESOLVED'):
                item.update(classification='UNKNOWN', reason='incomplete_snapshot')
    uncertain = (bool(gaps) or any(row['classification'] in ('UNKNOWN', 'CONFLICT') for row in jobs)
                 or any(row['ack_status'] in ('CONFLICT', 'UNVERIFIED') for row in stop))
    return {'status': 'UNKNOWN' if uncertain else 'OBSERVED', 'gaps': sorted(set(gaps)),
            'legacy': legacy, 'jobs': jobs, 'stop': stop, 'worker_holds': worker_holds,
            'action': 'HOLD'}
