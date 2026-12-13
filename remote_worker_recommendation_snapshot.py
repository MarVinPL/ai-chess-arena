"""One read-only coordinator view for #400 advice, never assignment authority."""
from contextlib import closing
from dataclasses import dataclass
import math
from pathlib import Path
import sqlite3
import time

import league
import tournament_checkpoint
from android_model_resource_policy import (
    AndroidMemoryEstimate, AndroidModelConfiguration, AndroidOperatorLimits,
)
from model_allowlist import AllowlistError, resolve_admitted_artifact
from remote_worker_assignment import check_assignment, table_exists
from remote_worker_model_registry import (
    WorkerModelRegistryError, _approved_gguf_in_snapshot,
)
from remote_worker_recommendations import (
    AssignmentRecommendation, DecisionWindow, PairingEvidence,
    WorkerRecommendationEvidence, read_recommendation_telemetry,
    recommend_android_workers,
)
from worker_telemetry import WORKER

# Short upper bound for advisory queue/admission evidence, not a reservation.
ADVICE_MAX_AGE_MS = 5_000
MAX_CANDIDATES = 256
# Do not interpret absence of an authority table as absence of its blockers.
ASSIGNMENT_TABLES = frozenset({
    'worker_tokens', 'worker_assignment_liveness', 'worker_job_safety',
    'worker_inference_capabilities', 'worker_inference_assignments',
    'worker_resource_reservations', 'worker_journal_init_fences',
    'worker_update_holds', 'worker_model_maintenance_holds',
    'worker_update_pause_requests', 'worker_update_resume',
    'worker_idle_update_recovery', 'worker_result_journal',
})


@dataclass(frozen=True)
class SelectedExecution:
    """Trusted coordinator selector, not a Worker-supplied request.

    Compare against current queue, roster, admission and exact artifact.
    Configuration is the requested execution, not evidence of Worker support.
    """
    tournament_id: int
    pairing_id: int
    side: str
    model_id: int
    version_id: int
    decision_id: int
    scope: str
    configuration: AndroidModelConfiguration
    protocol_version: int = 4


@dataclass(frozen=True)
class RuntimeFitEvidence:
    """Optional trusted, same-snapshot #295/#399/#398 evidence.

    No producer of complete evidence exists on main yet. In particular,
    a ready alias is not this evidence. A future reader must obtain all
    fields from authoritative sources in this transaction, never cached
    recommendation output or an unauthenticated Worker assertion.
    """
    worker_id: str
    selection: SelectedExecution
    consent_epoch: str
    resource_sample_id: str
    window: DecisionWindow
    limits: AndroidOperatorLimits
    supported_backends: frozenset[str]
    memory: AndroidMemoryEstimate
    verified_cached_sha256: str | None = None


@dataclass(frozen=True)
class CoordinatorRecommendationSnapshot:
    tournament_id: int
    requested_pairing_id: int
    selected_pairing_id: int | None
    side: str
    computed_at_ms: int
    queue_reason: str
    admission_reason: str
    recommendations: tuple[AssignmentRecommendation, ...]


def _validate_selection(selection):
    if (not isinstance(selection, SelectedExecution)
            or any(type(v) is not int or v < 1 for v in (
                selection.tournament_id, selection.pairing_id, selection.model_id,
                selection.version_id, selection.decision_id))
            or selection.side not in ('white', 'black')
            or selection.scope != 'PURE_AI'
            or type(selection.protocol_version) is not int
            or selection.protocol_version not in (2, 3, 4)
            or not isinstance(selection.configuration, AndroidModelConfiguration)):
        raise ValueError('Invalid selected Android execution')


def _queue(db, selection, tables):
    """Reuse durable priority and league order; never call a seeding writer."""
    if not {'tournaments', 'tournament_pairings', 'tournament_checkpoints'} <= tables:
        return None, None, 'queue_schema_unavailable'
    previous_factory = db.row_factory
    db.row_factory = sqlite3.Row
    try:
        tournament = db.execute('SELECT * FROM tournaments WHERE id=?',
                                (selection.tournament_id,)).fetchone()
        if tournament is None:
            return None, False, 'tournament_missing'
        try:
            checkpoint = tournament_checkpoint.load_from_connection(db, selection.tournament_id)
            pair = league.checkpointed_pairing(db, selection.tournament_id, checkpoint)
        except (ValueError, RuntimeError):
            return None, False, 'checkpoint_blocked'
        if pair is None:
            pair = league.pending_league_pairings(db, selection.tournament_id, limit=1).fetchone()
        if pair is None and tournament['rules_version'] == '2':
            # Only inspect an already-created round. next_draft_match may
            # create seeds or matches and must never be invoked here.
            if 'tournament_seeds' not in tables:
                return None, None, 'draft_schema_unavailable'
            seeds = db.execute('SELECT 1 FROM tournament_seeds WHERE tournament_id=? LIMIT 1',
                               (selection.tournament_id,)).fetchone()
            if seeds is not None:
                pair = db.execute("""SELECT id,white_model_id,black_model_id,stage,status
                    FROM tournament_pairings WHERE tournament_id=? AND stage='draft'
                    AND round_no=(SELECT MAX(round_no) FROM tournament_pairings
                        WHERE tournament_id=? AND stage='draft')
                    AND status='pending' ORDER BY match_no,id LIMIT 1""",
                    (selection.tournament_id, selection.tournament_id)).fetchone()
        if pair is None:
            return None, None, 'no_existing_pairing'
        pair = dict(pair)
        if pair['id'] != selection.pairing_id:
            return pair, False, 'pairing_not_next'
        if pair[selection.side + '_model_id'] != selection.model_id:
            return pair, False, 'selected_side_mismatch'
        if tournament['format'] != selection.scope:
            return pair, False, 'tournament_scope_mismatch'
        if tournament['status'] != 'running':
            return pair, False, 'tournament_not_running'
        if 'resume_blocked' not in tournament.keys():
            return pair, None, 'resume_state_unavailable'
        if tournament['resume_blocked'] != 0:
            return pair, False, 'resume_blocked'
        # The existing scheduler validates full resumed-game configuration,
        # schedule and STOP ownership separately. Do not equate checksum/
        # priority with this authority. Never recommend a new assignment
        # while a checkpoint remains to be reconciled.
        if checkpoint is not None:
            if checkpoint.get('side_to_move') not in (None, selection.side):
                return pair, False, 'checkpoint_side_mismatch'
            return pair, None, 'checkpoint_requires_coordinator_reconciliation'
        return pair, True, 'queue_current'
    finally:
        db.row_factory = previous_factory


def _admission(db, selection, pair, tables):
    if pair is None or pair['id'] != selection.pairing_id:
        return None, 'selected_pairing_unavailable'
    if not {'tournament_entries', 'league_models', 'model_versions',
            'model_admission_decisions', 'model_admission_history'} <= tables:
        return None, 'admission_schema_unavailable'
    if pair[selection.side + '_model_id'] != selection.model_id:
        return False, 'selected_side_mismatch'
    # Both roster entries must be pinned and currently admitted; no fallback
    # to latest version or digest-only alias.
    try:
        selected = None
        for model_id in (pair['white_model_id'], pair['black_model_id']):
            entry = db.execute('SELECT version_id FROM tournament_entries WHERE tournament_id=? AND model_id=?',
                               (selection.tournament_id, model_id)).fetchone()
            if entry is None or type(entry[0]) is not int:
                return False, 'roster_version_missing'
            approval = resolve_admitted_artifact(db, model_id=model_id,
                                                  version_id=entry[0], scope=selection.scope)
            if model_id == selection.model_id:
                selected = approval
        if selected is None or (
            selected['version_id'], selected['decision_id'], selected['sha256'], selected['size_bytes']
        ) != (selection.version_id, selection.decision_id,
              selection.configuration.sha256, selection.configuration.size_bytes):
            return False, 'exact_admission_mismatch'
        # Reuse the actual Android wire registry's unambiguous digest,
        # filename and size restrictions, in this very same transaction.
        wire = _approved_gguf_in_snapshot(db, selection.configuration.sha256)
        if (wire['model_id'], wire['version_id'], wire['decision_id']) != (
                selection.model_id, selection.version_id, selection.decision_id):
            return False, 'android_artifact_mismatch'
        columns = {r[1] for r in db.execute('PRAGMA table_info(model_versions)')}
        if 'draft_filename' in columns and db.execute(
            'SELECT draft_filename FROM model_versions WHERE id=?', (selection.version_id,),
        ).fetchone()[0]:
            return None, 'draft_execution_configuration_unconfirmed'
    except (AllowlistError, WorkerModelRegistryError):
        return False, 'exact_admission_blocked'
    return True, 'admission_current'


def _candidates(db, tables, worker_ids):
    if worker_ids is None:
        # Machine capability and telemetry are the known Android sources;
        # token-only or WWW registry presence is not platform evidence.
        sql = []
        if 'worker_inference_capabilities' in tables:
            sql.append('SELECT worker_id FROM worker_inference_capabilities')
        if 'worker_telemetry_preferences' in tables:
            sql.append('SELECT worker_id FROM worker_telemetry_preferences')
        worker_ids = (row[0] for row in db.execute(
            ' UNION '.join(sql) + ' ORDER BY worker_id LIMIT ?', (MAX_CANDIDATES+1,)
        )) if sql else ()
    from itertools import islice
    values = tuple(islice(worker_ids, MAX_CANDIDATES+1))
    if (len(values) > MAX_CANDIDATES
            or any(not isinstance(w, str) or not WORKER.fullmatch(w) for w in values)
            or len(set(values)) != len(values)):
        raise ValueError('Invalid or excessive recommendation candidates')
    return sorted(values)


def _runtime_evidence(db, selection, telemetry, now_ms, reader):
    if reader is None or not telemetry.consent_epoch or not telemetry.snapshot:
        return None
    sample = telemetry.snapshot.get('resources') or {}
    evidence = reader(db, selection, telemetry.worker_id, now_ms)
    if (not isinstance(evidence, RuntimeFitEvidence)
            or evidence.worker_id != telemetry.worker_id
            or evidence.selection != selection
            or evidence.consent_epoch != telemetry.consent_epoch
            or not sample.get('sample_id')
            or evidence.resource_sample_id != sample['sample_id']
            or not isinstance(evidence.window, DecisionWindow)
            or not evidence.window.is_current(now_ms)
            or not isinstance(evidence.limits, AndroidOperatorLimits)
            or not isinstance(evidence.supported_backends, frozenset)
            or not isinstance(evidence.memory, AndroidMemoryEstimate)
            or evidence.memory.configuration != selection.configuration
            or evidence.verified_cached_sha256 not in (None, selection.configuration.sha256)):
        return None
    return evidence


def read_coordinator_recommendations(db_path, selection: SelectedExecution, *,
                                     worker_ids=None, runtime_evidence_reader=None,
                                     clock=time.time) -> CoordinatorRecommendationSnapshot:
    """Internal advisory entry point. No HTTP, scheduler, lease or write.

    Every evaluation opens exactly one mode=ro transaction, reads every
    authority again and computes results before closing. A supplied runtime
    reader is trusted internal code and must use the provided connection
    (not external I/O or cached evidence). Default is intentionally unknown
    for full execution fit until a real producer exists. Errors propagate;
    callers must discard failed evaluations, never fall back to old advice.
    """
    _validate_selection(selection)
    uri = Path(db_path).resolve().as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db:
        db.execute('PRAGMA query_only=ON')
        db.execute('BEGIN')
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        now = clock()
        if type(now) not in (int, float) or not math.isfinite(now) or now <= 0:
            raise ValueError('Invalid recommendation time')
        now_ms = int(now*1000)
        if now_ms <= 0:
            raise ValueError('Invalid recommendation time')
        window = DecisionWindow(now_ms, now_ms+ADVICE_MAX_AGE_MS)
        pair, queue_ok, queue_reason = _queue(db, selection, tables)
        admitted, admission_reason = _admission(db, selection, pair, tables)
        pairing = PairingEvidence(selection.pairing_id, queue_ok, selection.configuration,
                                  window, admitted, window)
        candidates = []
        for worker_id in _candidates(db, tables, worker_ids):
            telemetry = read_recommendation_telemetry(db, worker_id, now_ms=now_ms)
            eligibility = None
            eligibility_window = window
            # A ready alias proves only current routing capability, never
            # exact runtime configuration or verified cache bytes.
            if ASSIGNMENT_TABLES <= tables:
                try:
                    check_assignment(db, worker_id, now, phone_job={
                        'model_sha256': selection.configuration.sha256,
                        'version': selection.protocol_version,
                    })
                except ValueError:
                    eligibility = False
                else:
                    checked = db.execute('SELECT checked_at FROM worker_inference_capabilities WHERE worker_id=?',
                                         (worker_id,)).fetchone()[0]
                    if isinstance(checked, (int, float)) and math.isfinite(checked):
                        eligibility_window = DecisionWindow(now_ms, min(
                            window.valid_until_ms, math.floor((checked+30)*1000)+1))
                        eligibility = True
            evidence = (_runtime_evidence(db, selection, telemetry, now_ms, runtime_evidence_reader)
                        if eligibility is True and admitted is True and queue_ok is True else None)
            if evidence is not None:
                eligibility_window = DecisionWindow(now_ms, min(
                    eligibility_window.valid_until_ms, evidence.window.valid_until_ms))
            elif eligibility is True:
                eligibility = None
            candidates.append(WorkerRecommendationEvidence(
                worker_id, eligibility, selection.configuration, eligibility_window,
                telemetry, evidence.limits if evidence else AndroidOperatorLimits(),
                evidence.supported_backends if evidence else None,
                evidence.memory if evidence else None,
                evidence.verified_cached_sha256 if evidence else None,
            ))
        results = recommend_android_workers(pairing, candidates, now_ms=now_ms)
        return CoordinatorRecommendationSnapshot(
            selection.tournament_id, selection.pairing_id, pair['id'] if pair else None,
            selection.side, now_ms, queue_reason, admission_reason, results,
        )
