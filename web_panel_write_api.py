"""Authenticated, same-Origin panel mutations.

The coordinator owns live game state. Local game mutations are explicit
callbacks executed under the existing lock; this module owns no duplicate state.
"""
import json
import re
import sqlite3

import hf_candidate_audit
import hf_candidate_downloads
import hf_candidate_reviews
import league
import model_admission
import model_allowlist
import model_permissions
import model_review_submissions
import model_store
import remote_worker_smoke_test
import runtime_executor
import tournament_auto_resume
import tournament_notifications
import tournament_start_requests
from model_exclusions import is_excluded_model_identity


def dispatch_panel_write(self, path, user, *, DB=None, lock, state, do_step, run_local_game,
                         stop_local_game, reset_local_game, get_tournament_thread,
                         get_tournament_stop_event, start_tournament,
                         _read_tournament_events, LIVE_EVENT_RETENTION_SECONDS,
                         fetch_hf_license_evidence):
    """Called only after the browser session and Origin gates."""
    if path == '/api/remote-workers/smoke-test':
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 1 <= length <= remote_worker_smoke_test.MAX_REQUEST_BYTES:
                raise remote_worker_smoke_test.SmokeTestValidationError(
                    'Nieprawidłowy rozmiar żądania smoke testu.'
                )
            payload = json.loads(self.rfile.read(length))
            worker_id, fen, timeout_s = remote_worker_smoke_test.validate_smoke_request(payload)
        except (ValueError, RecursionError, json.JSONDecodeError) as exc:
            error_message = (
                str(exc)
                if isinstance(exc, remote_worker_smoke_test.SmokeTestValidationError)
                else 'Nieprawidłowe żądanie smoke testu.'
            )
            self.send_json({
                'ok': False,
                'worker_id': None,
                'fen': None,
                'uci': None,
                'legal': False,
                'latency_ms': 0,
                'model_sha256': None,
                'status': 'invalid_request',
                'error': error_message,
            }, 400)
            return
        try:
            db_path = DB if DB is not None else league.DB
            result = remote_worker_smoke_test.run_fen_smoke_test(
                db_path,
                worker_id=worker_id,
                fen=fen,
                timeout_s=timeout_s,
            )
            self.send_json(result, 200)
        except remote_worker_smoke_test.SmokeTestConflictError as exc:
            self.send_json({
                'ok': False,
                'worker_id': worker_id,
                'fen': fen,
                'uci': None,
                'legal': False,
                'latency_ms': 0,
                'model_sha256': None,
                'status': 'unavailable',
                'error': str(exc),
            }, 409)
        except remote_worker_smoke_test.SmokeTestValidationError as exc:
            self.send_json({
                'ok': False,
                'worker_id': worker_id,
                'fen': fen,
                'uci': None,
                'legal': False,
                'latency_ms': 0,
                'model_sha256': None,
                'status': 'invalid_request',
                'error': str(exc),
            }, 400)
        except (OSError, sqlite3.Error):
            self.send_json({
                'ok': False,
                'worker_id': worker_id,
                'fen': fen,
                'uci': None,
                'legal': False,
                'latency_ms': 0,
                'model_sha256': None,
                'status': 'error',
                'error': 'Nie udało się wykonać smoke testu workera.',
            }, 503)
        return
    if path == '/api/tournament-notifications/read':
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 1 <= length <= 512:
                raise ValueError
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict) or set(payload) != {'id'}:
                raise ValueError
            event_id = payload['id']
            if not isinstance(event_id, str) or not re.fullmatch(r'[a-f0-9]{32}|legacy-[a-f0-9]{64}-[0-9]{1,4}', event_id):
                raise ValueError
            events = _read_tournament_events()
            with league.connect() as c:
                c.execute('BEGIN IMMEDIATE')
                marked = tournament_notifications.mark_group_read(
                    c, user, event_id, events, LIVE_EVENT_RETENTION_SECONDS)
            if marked:
                self.send_json({'ok': True})
            else:
                self.send_json({'error': 'Powiadomienie się zmieniło. Odśwież listę.'}, 409)
        except (ValueError, RecursionError):
            self.send_json({'error': 'Nieprawidłowe powiadomienie.'}, 400)
        except (OSError, sqlite3.Error):
            self.send_json({'error': 'Nie udało się zapisać odczytu.'}, 503)
        return
    if path in ('/api/models/register','/api/models/license-evidence','/api/models/verify-license','/api/tournaments','/api/models/download','/api/models/cleanup','/api/tournaments/start','/api/tournaments/stop','/api/tournaments/admissions','/api/tournaments/entries','/api/model-admission/admit','/api/model-admission/revoke','/api/model-review-submissions','/api/model-review-submissions/action','/api/hf-candidates/audit','/api/hf-candidates/review','/api/hf-candidates/review-action','/api/hf-candidates/download-start','/api/hf-candidates/download-cancel','/api/hf-candidates/download-resume','/api/hf-candidates/download-plan/refresh','/api/model-permissions/request','/api/model-permissions/decision','/api/hf-candidates/runtime-enqueue','/api/hf-candidates/runtime-cancel','/api/hf-candidates/runtime-enable','/api/hf-candidates/runtime-batch-create','/api/hf-candidates/runtime-batch-approve','/api/hf-candidates/runtime-batch-revoke'):
        try:
            length = int(self.headers.get('Content-Length','0'))
            payload = json.loads(self.rfile.read(length) or b'{}')
            if path == '/api/model-permissions/request':
                with league.connect() as c:
                    result = model_permissions.request_permission(
                        c, model_id=payload.get('model_id'), repo_id=payload.get('repo_id'),
                        revision=payload.get('revision'), artifact_sha256=payload.get('artifact_sha256'),
                        scope=payload.get('scope'), confirm=payload.get('confirm') is True,
                        reason=payload.get('reason', ''), snapshot=payload.get('snapshot'),
                        actor=self.authenticated_user())
            elif path == '/api/hf-candidates/runtime-enqueue':
                result = runtime_executor.enqueue(
                    model_id=payload.get('model_id'), repo_id=payload.get('repo_id'),
                    revision=payload.get('revision'), artifact_sha256=payload.get('artifact_sha256'),
                    artifact_key=payload.get('artifact_key'),
                    permission_request_id=payload.get('permission_request_id'),
                    timeout_seconds=payload.get('timeout_seconds', runtime_executor.DEFAULT_TIMEOUT_SECONDS),
                    actor=self.authenticated_user())
            elif path == '/api/hf-candidates/runtime-cancel':
                result = runtime_executor.cancel(payload.get('job_id'))
            elif path == '/api/hf-candidates/runtime-enable':
                result = runtime_executor.set_execution_enabled(
                    enabled=payload.get('enabled'), confirm=payload.get('confirm') is True,
                    actor=self.authenticated_user(), reason=payload.get('reason', ''))
            elif path == '/api/hf-candidates/runtime-batch-create':
                result = runtime_executor.create_batch(
                    job_ids=payload.get('job_ids'), actor=self.authenticated_user())
            elif path == '/api/hf-candidates/runtime-batch-approve':
                result = runtime_executor.approve_batch(
                    batch_id=payload.get('batch_id'), confirm=payload.get('confirm') is True,
                    actor=self.authenticated_user(), reason=payload.get('reason', ''),
                    approval_seconds=payload.get('approval_seconds', 600))
            elif path == '/api/hf-candidates/runtime-batch-revoke':
                result = runtime_executor.revoke_batch(
                    batch_id=payload.get('batch_id'), actor=self.authenticated_user(),
                    reason=payload.get('reason', ''))
            elif path == '/api/model-permissions/decision':
                request_id = payload.get('request_id')
                if isinstance(request_id, bool) or not isinstance(request_id, int):
                    raise ValueError('Nieprawidłowy identyfikator żądania.')
                with league.connect() as c:
                    result = model_permissions.decide_permission(
                        c, request_id=request_id, action=payload.get('action'),
                        confirm=payload.get('confirm') is True, reason=payload.get('reason', ''),
                        actor=self.authenticated_user())
            elif path == '/api/hf-candidates/download-cancel':
                result = hf_candidate_downloads.cancel(payload.get('job_id'))
            elif path == '/api/hf-candidates/download-resume':
                if payload.get('confirm_resume') is not True:
                    raise ValueError('Wymagane jawne zatwierdzenie wznowienia pobierania.')
                result = hf_candidate_downloads.resume(payload.get('job_id'))
            elif path == '/api/hf-candidates/download-plan/refresh':
                result = hf_candidate_downloads.refresh_plan()
            elif path == '/api/hf-candidates/download-start':
                if payload.get('confirm_download') is not True:
                    raise ValueError('Wymagane jawne zatwierdzenie pobrania partii.')
                result = hf_candidate_downloads.start(payload.get('candidates'), source='manual')
            elif path == '/api/hf-candidates/review':
                with league.connect() as c:
                    result = hf_candidate_reviews.save(c, payload, actor=self.authenticated_user() or 'arena')
            elif path == '/api/hf-candidates/review-action':
                with league.connect() as c:
                    result = hf_candidate_reviews.apply_proposal_action(
                        c, proposal_id=payload.get('proposal_id'), action=payload.get('action'),
                        reason=payload.get('reason', ''), actor=self.authenticated_user() or 'arena',
                        catalog=hf_candidate_audit.load_catalog())
            elif path == '/api/hf-candidates/audit':
                if not hf_candidate_audit.AUDIT_LOCK.acquire(blocking=False):
                    raise ValueError('Inny audyt Hugging Face już trwa; spróbuj ponownie za chwilę.')
                try:
                    report = hf_candidate_audit.audit_candidate(payload.get('catalog_id'))
                    with league.connect() as c:
                        hf_candidate_audit.save_report(c, report)
                    result = report
                finally:
                    hf_candidate_audit.AUDIT_LOCK.release()
            elif path == '/api/model-review-submissions/action':
                with league.connect() as c:
                    allowed_ids = {
                        item['model_id'] for item in model_allowlist.load_allowlist(c)['models']
                        if item.get('status') in {'eligible', 'restricted'} and item['model_id'] != 6
                    }
                    result = model_review_submissions.apply_action(
                        c, submission_id=payload.get('submission_id'), action=payload.get('action'),
                        actor='arena', reason=payload.get('reason', ''), payload=payload.get('proposal'),
                        allowed_model_ids=allowed_ids)
            elif path == '/api/model-review-submissions':
                with league.connect() as c:
                    allowed_ids = {
                        item['model_id'] for item in model_allowlist.load_allowlist(c)['models']
                        if item.get('status') in {'eligible', 'restricted'} and item['model_id'] != 6
                    }
                    result = model_review_submissions.submit(c, payload, allowed_model_ids=allowed_ids)
            elif path in ('/api/model-admission/admit','/api/model-admission/revoke'):
                with league.connect() as c:
                    result = model_admission.apply_decision(
                        c, model_id=int(payload.get('model_id', 0)),
                        action='admit' if path.endswith('/admit') else 'revoke',
                        confirm=payload.get('confirm') is True, reason=payload.get('reason', ''),
                        version_id=payload.get('version_id'), artifact_pin=payload.get('artifact_pin'),
                        expected_decision_id=payload.get('expected_decision_id'), draft_pin=payload.get('draft_pin'),
                    )
            elif path == '/api/models/license-evidence':
                version_id = int(payload.get('version_id', 0))
                if version_id < 1:
                    raise ValueError('Nieprawidłowy identyfikator wersji modelu')
                with league.connect() as c:
                    row = c.execute('''SELECT v.id,v.source,v.metadata_json,m.name
                            FROM model_versions v JOIN league_models m ON m.id=v.model_id
                            WHERE v.id=?''', (version_id,)).fetchone()
                if row is None:
                    raise ValueError('Nieznana wersja modelu')
                if is_excluded_model_identity(name=row['name'], source=row['source'], metadata=row['metadata_json']):
                    raise ValueError('Model jest wyłączony z AI Chess Arena (Issue #71); nie można przetwarzać go jako kandydata do zatwierdzenia')
                evidence = fetch_hf_license_evidence(row['source'])
                with league.connect() as c:
                    current = c.execute('SELECT metadata_json FROM model_versions WHERE id=?', (version_id,)).fetchone()
                    if current is None:
                        raise ValueError('Wersja modelu została usunięta podczas pobierania dowodów')
                    metadata = json.loads(current['metadata_json'] or '{}')
                    metadata['license_evidence'] = evidence
                    c.execute('UPDATE model_versions SET metadata_json=? WHERE id=?', (json.dumps(metadata, ensure_ascii=False), version_id))
                result = {'version_id': version_id, 'evidence': evidence, 'license_verified': False}
            elif path == '/api/models/verify-license':
                if payload.get('confirm_review') is not True:
                    raise ValueError('Wymagane jawne potwierdzenie samodzielnego sprawdzenia licencji')
                version_id = int(payload.get('version_id', 0))
                if version_id < 1:
                    raise ValueError('Nieprawidłowy identyfikator wersji modelu')
                with league.connect() as c:
                    row = c.execute('SELECT id,source,license,metadata_json FROM model_versions WHERE id=?', (version_id,)).fetchone()
                    if row is None:
                        raise ValueError('Nieznana wersja modelu')
                    source = (row['source'] or '').strip()
                    license_name = (payload.get('license') or row['license'] or '').strip()
                    metadata = json.loads(row['metadata_json'] or '{}')
                    model_name = c.execute('SELECT name FROM league_models WHERE id=(SELECT model_id FROM model_versions WHERE id=?)', (version_id,)).fetchone()['name']
                    if is_excluded_model_identity(name=model_name, source=source, metadata=metadata):
                        raise ValueError('Model jest trwale wyłączony z AI Chess Arena (Issue #71); nie można zatwierdzić licencji')
                    evidence = metadata.get('license_evidence') or {}
                    has_license_document = bool(evidence.get('license_files') or evidence.get('license'))
                    if not source or not source.startswith('https://') or not license_name or license_name.lower() in ('nieustalona','unknown','n/a','unverified','unspecified','none'):
                        raise ValueError('Wersja wymaga źródła HTTPS i konkretnego identyfikatora licencji')
                    if not row['license'] and not has_license_document:
                        raise ValueError('Najpierw pobierz dowody z repozytorium; nie znaleziono deklaracji ani pliku licencji')
                    c.execute('UPDATE model_versions SET license=?,license_verified=1 WHERE id=?', (license_name, version_id))
                result = {'version_id': version_id, 'license_verified': True}
            elif path == '/api/models/register':
                result = league.register_model(payload.get('name',''),payload.get('filename'),payload.get('source',''),payload.get('license',''),payload.get('metadata'),payload.get('format','PURE_AI'),bool(payload.get('license_verified',False)))
            elif path == '/api/tournaments/start':
                tournament_id = int(payload.get('tournament_id', 0))
                try:
                    result = start_tournament(tournament_id)
                except tournament_start_requests.PhonesNotReady:
                    if payload.get('wait_for_phones') is not True:
                        raise
                    result = tournament_start_requests.TournamentStartRequests(league.DB).send(
                        tournament_id, actor='panel')
            elif path == '/api/tournaments/admissions':
                if get_tournament_thread() and get_tournament_thread().is_alive():
                    raise RuntimeError('Najpierw bezpiecznie zatrzymaj aktywny turniej')
                result = league.create_late_admission_batch(
                    int(payload.get('parent_tournament_id', 0)), payload.get('model_ids'))
            elif path == '/api/tournaments/entries':
                if get_tournament_thread() and get_tournament_thread().is_alive():
                    raise RuntimeError('Nie można zmieniać składu podczas aktywnego turnieju')
                result = league.add_prestart_tournament_entries(
                    int(payload.get('tournament_id', 0)), payload.get('model_ids'))
            elif path == '/api/tournaments/stop':
                active = bool(get_tournament_thread() and get_tournament_thread().is_alive())
                if active:
                    get_tournament_stop_event().set()
                    result = {'status': 'stop_requested', 'checkpoint_required': True}
                else:
                    waited = tournament_start_requests.TournamentStartRequests(league.DB).close_open('cancelled')
                    result = {'status': 'wait_cancelled' if waited else 'not_running'}
                # A restart must not undo this Stop, even before the runner has ended.
                tournament_auto_resume.user_stop(league.DB)
            elif path == '/api/models/download':
                if payload.get('confirm_download') is not True:
                    raise ValueError('Wymagane jawne potwierdzenie pobrania')
                result = model_store.download_version(
                    int(payload.get('version_id',0)), payload.get('url',''), payload.get('filename',''),
                    payload.get('sha256',''), int(payload.get('size_bytes',0)),
                    bool(payload.get('license_verified',False)))
            elif path == '/api/models/cleanup':
                if payload.get('confirm_delete') is not True:
                    raise ValueError('Wymagane jawne potwierdzenie usunięcia kopii areny')
                if not model_store.MODEL_LIFECYCLE_LOCK.acquire(blocking=False):
                    raise RuntimeError('Nie można usuwać modeli podczas aktywnego turnieju lub pobierania; spróbuj później')
                try:
                    result = model_store.cleanup_version(int(payload.get('version_id',0)))
                finally:
                    model_store.MODEL_LIFECYCLE_LOCK.release()
            else:
                result = league.create_round_robin(payload.get('name','Tournament'),payload.get('format','PURE_AI'),payload.get('qualification_percent',80))
            self.send_json(result, 200 if path in ('/api/model-permissions/decision','/api/hf-candidates/download-start','/api/hf-candidates/download-cancel','/api/hf-candidates/download-resume','/api/hf-candidates/download-plan/refresh','/api/hf-candidates/review','/api/hf-candidates/review-action','/api/hf-candidates/audit','/api/models/verify-license','/api/models/license-evidence','/api/model-admission/admit','/api/model-admission/revoke') else 201)
        except Exception as e:
            self.send_json({'error':str(e)},422)
    elif path == '/api/step':
        try:
            with lock: do_step(); self.send_json(state())
        except Exception as e:
            with lock: self.send_json({'error':str(e), **state()}, 422)
    elif path == '/api/run':
        with lock:
            run_local_game()
            self.send_json(state())
    elif path == '/api/stop':
        with lock: stop_local_game(); self.send_json(state())
    elif path == '/api/reset':
        with lock:
            reset_local_game()
            self.send_json(state())
    else: self.send_error(404)
