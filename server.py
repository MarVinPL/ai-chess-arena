#!/usr/bin/env python3
import calendar, csv, hashlib, io, json, os, re, shutil, signal, sqlite3, threading, time, urllib.request, urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4
from urllib.parse import parse_qs as parse_query
import chess, chess.pgn
from elimination_chess import EliminationBoard
import league
import model_store
import model_allowlist
import model_admission
import model_review_submissions
import hf_candidate_audit
import hf_candidate_reviews
import hf_candidate_downloads
import hf_candidate_queue
import hf_candidate_runtime
from model_exclusions import is_excluded_model_identity
import engine_runner
import runtime_factory
import adjudication
import passkey_test
import tournament_auto_resume
import tournament_checkpoint
import tournament_notifications
import tournament_start_requests
import worker_model_sync

import tournament_statistics
import tournament_eta
import remote_worker_tokens
import worker_telemetry
import arena_auth
import model_permissions
import runtime_executor
from runtime_deployment import resolve_runtime_deployment
from runtime_startup import recover_runtime_on_startup
from runtime_supervisor_ipc import supervisor_request
from runtime_supervisor import SQLiteRuntimeUnitStore
from runtime_supervisor_client import RuntimeSupervisorClientRunner
from runtime_api_worker import RuntimeApiWorker
from runtime_lease_broker import RuntimeLeaseBrokerServer
from runtime_process_config import (
    background_jobs_enabled, resolve_log_directory, resolve_process_settings,
)
import remote_worker_metrics
from remote_worker_registry import registry_snapshot
import remote_worker_job_registry
from remote_worker_http_validation import read_worker_json, WorkerRequestError
from remote_worker_rate_policy import WorkerRatePolicy
from worker_backend import dispatch_worker_post
from web_panel_backend import dispatch_panel_get, dispatch_panel_post
from web_panel_assets import send_html_file, send_panel_asset, send_public_icon
import remote_worker_execution_view
import remote_worker_jobs
import remote_worker_update_events
import remote_worker_version_reports
import android_release_feed
import worker_release_page
import public_game_view

def _route_path(request_target):
    """Return the URL path without its query string for HTTP route matching."""
    return urlsplit(request_target).path


def _serve_http_until_shutdown(http_server, shutdown_requested):
    """Serve threaded HTTP requests with a signal-safe, bounded poll interval."""
    http_server.timeout = 0.5
    try:
        while not shutdown_requested.is_set():
            http_server.handle_request()
    finally:
        http_server.server_close()


ROOT = Path(__file__).resolve().parent
MODEL_DIR = model_store.MANAGED_DIR
DB, HOST, PORT = resolve_process_settings(root=ROOT)
# Every API-owned SQLite subsystem must use the same explicitly selected DB.
league.DB = DB
hf_candidate_downloads.DB_PATH = DB
LOG_DIR = resolve_log_directory(root=ROOT)
_worker_rate_policy = WorkerRatePolicy()
_android_release_feed = android_release_feed.ReleaseCandidateFeed()
MODEL_RESPONSES_LOG = LOG_DIR / 'model-responses.jsonl'
LIVE_EVENTS_LOG = LOG_DIR / 'recent-events.jsonl'
MODEL_RESPONSE_RETENTION_SECONDS = 3 * 24 * 60 * 60
LIVE_EVENT_RETENTION_SECONDS = 7 * 24 * 60 * 60
LOG_MAX_BYTES = 1024 * 1024
LLM = 'http://127.0.0.1:8088/v1/chat/completions'
lock = threading.RLock()
board = EliminationBoard()
moves, timings = [], []
illegal_moves = 0
running = False
started_at = time.time()
last_error = ''
last_move = None
tournament_thread = None
tournament_stop_event = threading.Event()
tournament_runtime = None
tournament_error = ''
live_status = {'stage':'idle','message':'Oczekiwanie na turniej','model':None,'color':None,'fen':None,'legal_moves':[],'response':None,'updated_at':time.time(),'generation_started_at':None,'moves':[],'events':[]}
live_lock = threading.RLock()

def _recent_jsonl_lines(path, retention_seconds):
    """Return recent valid (raw line, record) pairs from a bounded file tail."""
    try:
        with path.open('rb') as stream:
            size = stream.seek(0, os.SEEK_END)
            start = max(0, size - LOG_MAX_BYTES)
            # Read one preceding byte to identify a record cut by the limit.
            stream.seek(max(0, start - 1))
            chunk = stream.read(LOG_MAX_BYTES + int(start > 0))
    except FileNotFoundError:
        return []
    if start:
        chunk = chunk[1:] if chunk.startswith(b'\n') else chunk.partition(b'\n')[2]
    cutoff = time.time() - retention_seconds
    records = []
    for line in chunk.split(b'\n'):
        try:
            record = json.loads(line)
            if not isinstance(record, dict):
                continue
            stamp = record.get('at')
            created = calendar.timegm(time.strptime(stamp, '%Y-%m-%dT%H:%M:%SZ'))
            if created >= cutoff:
                records.append((line, record))
        except (ValueError, TypeError, RecursionError):
            continue
    return records


def _write_jsonl(path, lines, max_entries):
    # Keep the longest complete suffix that fits both limits.
    kept = []
    remaining = LOG_MAX_BYTES
    for line in reversed(lines[-max_entries:]):
        size = len(line) + 1
        if size > remaining:
            break
        kept.append(line)
        remaining -= size
    temporary = path.with_suffix(path.suffix + '.tmp')
    try:
        temporary.write_bytes(b''.join(line + b'\n' for line in reversed(kept)))
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _prune_jsonl(path, retention_seconds, max_entries):
    """Apply maintenance retention under the same lock as event writes."""
    with live_lock:
        if path.exists():
            lines = [line for line, _ in _recent_jsonl_lines(path, retention_seconds)]
            _write_jsonl(path, lines, max_entries)


def _append_jsonl(path, record, max_entries, retention_seconds):
    """Publish complete records atomically and enforce age/count/size retention."""
    line = json.dumps(record, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    if len(line) >= LOG_MAX_BYTES:
        return
    with live_lock:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        lines = [line for line, _ in _recent_jsonl_lines(path, retention_seconds)]
        _write_jsonl(path, [*lines, line], max_entries)


def _read_jsonl(path, limit, retention_seconds):
    try:
        return [record for _, record in _recent_jsonl_lines(path, retention_seconds)[-limit:]]
    except OSError:
        return []



def _event_journal(raw_query):
    if len(raw_query) > 1024:
        raise ValueError('Zapytanie jest za długie.')
    query = parse_qs(raw_query, keep_blank_values=True, strict_parsing=True, max_num_fields=5)
    allowed = {'limit', 'before', 'tournament_id', 'pairing_id', 'stage'}
    if any(key not in allowed or len(values) != 1 for key, values in query.items()):
        raise ValueError('Nieprawidłowe filtry dziennika.')

    def number(key, default=None):
        value = query.get(key, [None])[0]
        if value is None:
            return default
        if not re.fullmatch(r'[1-9][0-9]{0,17}', value):
            raise ValueError('Nieprawidłowa liczba w filtrze.')
        return int(value)

    limit = number('limit', 25)
    if limit > 100:
        raise ValueError('Maksymalny rozmiar strony to 100.')
    tournament_id, pairing_id = number('tournament_id'), number('pairing_id')
    stage = query.get('stage', [None])[0]
    if stage is not None and not re.fullmatch(r'[a-z][a-z_]{0,63}', stage):
        raise ValueError('Nieprawidłowy etap.')
    before = query.get('before', [None])[0]
    if before is not None and not re.fullmatch(r'[a-f0-9]{32}|legacy-[a-f0-9]{64}-[0-9]{1,4}', before):
        raise ValueError('Nieprawidłowy kursor.')

    entries = [
        entry for entry in _read_tournament_events()
        if (tournament_id is None or entry['tournament_id'] == tournament_id)
        and (pairing_id is None or entry['pairing_id'] == pairing_id)
        and (stage is None or entry['stage'] == stage)
    ]
    if before is not None:
        offset = next((i for i, entry in enumerate(entries) if entry['id'] == before), None)
        if offset is None:
            return None
        entries = entries[offset + 1:]
    page = entries[:limit]
    return {'events': page, 'next_before': page[-1]['id'] if len(entries) > limit else None}


def _read_tournament_events():
    records = _recent_jsonl_lines(LIVE_EVENTS_LOG, LIVE_EVENT_RETENTION_SECONDS)[-500:]
    entries = []
    legacy_counts = {}
    for line, record in reversed(records):
        record_stage = record.get('stage')
        if not isinstance(record_stage, str) or not re.fullmatch(r'[a-z][a-z_]{0,63}', record_stage):
            continue
        event_id = record.get('event_id')
        if not isinstance(event_id, str) or not re.fullmatch(r'[a-f0-9]{32}', event_id):
            # Count identical legacy records from the newest end. Dropping
            # older retained entries does not renumber the survivors.
            digest = hashlib.sha256(line).hexdigest()
            occurrence = legacy_counts.get(digest, 0) + 1
            legacy_counts[digest] = occurrence
            event_id = f'legacy-{digest}-{occurrence}'
        entry = {'id': event_id, 'at': record['at'], 'stage': record_stage}
        for key in ('tournament_id', 'pairing_id', 'game_id'):
            value = record.get(key)
            entry[key] = value if type(value) is int and value > 0 else None
        for key in ('worker_id', 'job_id'):
            value = record.get(key)
            entry[key] = value if isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}', value) else None
        entries.append(entry)
    # Stable sort preserves append order among timestamps with equal precision.
    entries.sort(key=lambda entry: entry['at'], reverse=True)
    return entries


def set_live(stage, message, **fields):
    with live_lock:
        now = time.time()
        boundary = stage in ('tournament_preflight', 'starting', 'passkey_prepare', 'pairing_select', 'game_prepare', 'game_resume_prepare')
        if boundary:
            for key in ('model', 'color', 'question_no', 'response', 'proposed_move',
                        'elapsed_seconds', 'error', 'result', 'failure_reason'):
                live_status.pop(key, None)
        if stage in ('tournament_preflight', 'starting', 'passkey_prepare', 'pairing_select'):
            for key in ('pairing_id', 'pairing_stage', 'game_id', 'white', 'black',
                        'last_move', 'fen', 'moves', 'legal_moves'):
                live_status.pop(key, None)
            live_status.update(moves=[], legal_moves=[])
        context_changed = any(key in fields and fields[key] != live_status.get(key)
                              for key in ('tournament_id', 'pairing_id', 'model', 'question_no', 'execution_phase', 'asset_kind'))
        if stage != live_status.get('stage') or context_changed or boundary:
            live_status['stage_started_at'] = now
        else:
            live_status.setdefault('stage_started_at', now)
        if stage != 'model_downloading':
            live_status.pop('download_received_bytes', None)
            live_status.pop('download_total_bytes', None)
        if stage not in ('model_downloading', 'model_verifying', 'model_asset_ready'):
            live_status.pop('asset_kind', None)
        if stage == 'generating':
            fields.setdefault('generation_started_at', live_status['stage_started_at'])
        elif 'generation_started_at' not in fields:
            fields['generation_started_at'] = None
        # Worker attribution is per event. Never inherit identifiers from
        # a previous live event when the tournament changes jobs or players.
        for identity_key in ('worker_id', 'job_id'):
            if identity_key not in fields:
                live_status.pop(identity_key, None)
        if stage not in ('model_downloading', 'model_verifying', 'model_asset_ready'):
            fields.pop('asset_kind', None)
        if stage != 'model_downloading':
            fields.pop('download_received_bytes', None)
            fields.pop('download_total_bytes', None)
        # Pair reservation and checkpoint creation are not active inference.
        if stage in ('waiting_for_phones', 'game_prepare', 'game_resume_prepare', 'game_ready'):
            fields['game_state'] = 'preparing'
        elif stage in ('game_running', 'game_resumed', 'move_played') or (
                stage == 'generating'
                and fields.get('execution_phase', live_status.get('execution_phase')) == 'game'):
            # Also ends 'preparing' after a wait for a phone in the middle of a game.
            fields['game_state'] = 'active'
        elif stage in ('game_finished', 'game_adjudicated'):
            fields['game_state'] = 'finished'
        elif stage in ('game_failed', 'error', 'failed', 'blocked'):
            fields['game_state'] = 'failed'
        elif stage == 'stopped':
            fields['game_state'] = 'paused'
        elif stage in ('idle', 'completed', 'starting', 'tournament_preflight',
                       'passkey_prepare', 'pairing_select'):
            fields['game_state'] = 'none'
        live_status.update({'stage':stage,'message':message,'updated_at':now,**fields})
        event_fields = ('white','black','model','color','response','proposed_move','last_move','pairing_id','question_no','error','result','tournament_id','game_id','move_count','elapsed_seconds','adjudication_status','adjudication_reason','failure_reason','pairing_stage','worker_id','job_id')
        event = {'event_id':uuid4().hex,'at':time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now)),
                 'stage':stage,'message':message,
                 **{k:v for k,v in fields.items() if k in event_fields}}
        live_status['events'] = ([event] + live_status.get('events', []))[:40]
        try:
            _append_jsonl(LIVE_EVENTS_LOG, event, 500, LIVE_EVENT_RETENTION_SECONDS)
            response = fields.get('response')
            if isinstance(response, str) and response.strip():
                _append_jsonl(MODEL_RESPONSES_LOG, {
                    'at': event['at'], 'stage': stage, 'model': fields.get('model'),
                    'color': fields.get('color'), 'pairing_id': fields.get('pairing_id'),
                    'response': response, 'proposed_move': fields.get('proposed_move'),
                    'elapsed_seconds': fields.get('elapsed_seconds'),
                }, 200, MODEL_RESPONSE_RETENTION_SECONDS)
        except OSError as exc:
            # Logging is best-effort and must never abort a running tournament.
            live_status['log_write_error'] = str(exc)


def refresh_live(job_id):
    """Confirm that the live event still describes this job, without a new event."""
    with live_lock:
        if live_status.get('stage') != 'generating' or live_status.get('job_id') != job_id:
            return False
        live_status['updated_at'] = time.time()
        return True


_LOCAL_RESOURCE_INTERVAL = 5.0
_local_resource_lock = threading.Lock()
_local_resource_measurement = None


def _read_host_memory():
    fields = ('MemAvailable', 'MemTotal', 'SwapFree', 'SwapTotal')
    values = {}
    try:
        for line in Path('/proc/meminfo').read_text().splitlines():
            key, _, value = line.partition(':')
            if key in fields:
                amount, unit = value.split()
                if unit == 'kB' and int(amount) >= 0:
                    values[key] = int(amount) * 1024
    except (OSError, ValueError):
        return {}
    return values


def _read_host_cpu():
    try:
        with Path('/proc/stat').open() as stream:
            name, *values = stream.readline().split()
        if name == 'cpu' and len(values) >= 8:
            # Guest counters are already included in user and nice.
            ticks = tuple(map(int, values[:8]))
            if min(ticks) >= 0:
                return ticks
    except (OSError, ValueError):
        pass
    return None


def _host_cpu_percent(previous, current):
    if previous is None or current is None:
        return None
    deltas = [after - before for before, after in zip(previous, current)]
    total_ticks = sum(deltas)
    if min(deltas) < 0 or total_ticks == 0:
        return None
    idle_ticks = deltas[3] + deltas[4]
    return round(100 * (total_ticks - idle_ticks) / total_ticks, 1)


def _local_execution_resources():
    """Share one rate-limited host sample across concurrent panel requests."""
    global _local_resource_measurement
    with _local_resource_lock:
        now = time.monotonic()
        previous = _local_resource_measurement
        if previous and now - previous[0] < _LOCAL_RESOURCE_INTERVAL:
            return previous[3].copy()

        host_cpu = _read_host_cpu()
        process_cpu = time.process_time()
        memory = _read_host_memory()
        try:
            load = round(os.getloadavg()[0], 2)
        except (OSError, AttributeError):
            load = None
        try:
            disk = shutil.disk_usage(MODEL_DIR)
        except OSError:
            disk = None

        available, total = memory.get('MemAvailable'), memory.get('MemTotal')
        swap_free, swap_total = memory.get('SwapFree'), memory.get('SwapTotal')
        window = now - previous[0] if previous else None
        snapshot = {
            'observed_at': time.time(),
            'sample_window_seconds': round(window, 1) if window is not None else None,
            'memory_available_mib': available // 1048576 if available is not None else None,
            'memory_total_mib': total // 1048576 if total is not None else None,
            'memory_used_mib': (total - available) // 1048576
            if total is not None and available is not None and available <= total else None,
            'swap_total_bytes': swap_total,
            'swap_used_bytes': swap_total - swap_free
            if swap_total is not None and swap_free is not None and swap_free <= swap_total else None,
            'model_disk_total_bytes': disk.total if disk is not None else None,
            'model_disk_free_bytes': disk.free if disk is not None else None,
            'cpu_load_1m': load,
            'cpu_logical_count': os.cpu_count(),
            'host_cpu_percent': _host_cpu_percent(previous[1], host_cpu) if previous else None,
            'panel_process_cpu_percent': round(100 * (process_cpu - previous[2]) / window, 1)
            if previous else None,
        }
        _local_resource_measurement = (now, host_cpu, process_cpu, snapshot)
        return snapshot.copy()


def get_live():
    with live_lock:
        snapshot = dict(live_status)
        if not snapshot.get('events'):
            snapshot['events'] = list(reversed(_read_jsonl(LIVE_EVENTS_LOG, 40, LIVE_EVENT_RETENTION_SECONDS)))
            responses = _read_jsonl(MODEL_RESPONSES_LOG, 1, MODEL_RESPONSE_RETENTION_SECONDS)
            if responses:
                snapshot['response'] = responses[-1].get('response')
        snapshot['stop_requested'] = tournament_stop_event.is_set() and bool(tournament_thread and tournament_thread.is_alive())
        snapshot.setdefault('game_state', 'none')
        snapshot['executor'] = 'local' if snapshot.get('execution_phase') in ('model_test', 'game') and snapshot.get('stage') not in ('stopped', 'completed', 'error', 'failed', 'blocked') else None
        snapshot['remote_worker_status'] = 'unavailable'
    # #359: phone games are not played by the VPS; stages come from durable state.
    if (snapshot['executor'] == 'local' and snapshot.get('execution_phase') == 'game'
            and remote_worker_execution_view.current.is_remote(snapshot.get('tournament_id'))):
        snapshot['executor'] = 'remote'
    snapshot['remote_execution'] = remote_worker_execution_view.current.snapshot(DB, snapshot)
    if snapshot['remote_execution'] is not None:
        snapshot['remote_worker_status'] = 'observed'
    snapshot['local_resources'] = _local_execution_resources()
    return snapshot


def _is_managed_filename(filename):
    try:
        path = (model_store.MANAGED_DIR / filename).resolve()
        return path.parent == model_store.MANAGED_DIR.resolve() and path.suffix.lower() == '.gguf'
    except (OSError, TypeError):
        return False


def models():
    # Only models with an explicitly verified license may enter the match selector.
    with league.connect() as c:
        rows = c.execute('''SELECT DISTINCT v.filename FROM model_versions v
            JOIN league_models m ON m.id=v.model_id
            WHERE m.active=1 AND v.status='downloaded' AND v.license_verified=1
            AND v.filename IS NOT NULL ORDER BY v.filename''').fetchall()
    return sorted(r['filename'] for r in rows
                  if (model_store.MANAGED_DIR / r['filename']).is_file()
                  and _is_managed_filename(r['filename']))

def active_model():
    found = models()
    return found[0] if found else None


def _worker_telemetry_cleanup_loop(shutdown_requested):
    store = worker_telemetry.WorkerTelemetryStore(DB)
    while not shutdown_requested.is_set():
        try:
            store.cleanup()
        except sqlite3.Error:
            print('Worker telemetry retention cleanup failed', flush=True)
        shutdown_requested.wait(60)


def db_init():
    DB.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    league.init()
    tournament_checkpoint.ensure_schema(DB)
    worker_telemetry.WorkerTelemetryStore(DB).ensure_schema()
    with sqlite3.connect(DB) as c:
        tournament_notifications.ensure_schema(c)
        c.execute('''CREATE TABLE IF NOT EXISTS games (
            id INTEGER PRIMARY KEY, started_at TEXT NOT NULL, ended_at TEXT NOT NULL,
            white_model TEXT NOT NULL, black_model TEXT NOT NULL, result TEXT NOT NULL,
            pgn TEXT NOT NULL, move_count INTEGER NOT NULL, illegal_attempts INTEGER NOT NULL,
            avg_move_seconds REAL NOT NULL)''')
        cols = {r[1] for r in c.execute('PRAGMA table_info(games)')}
        c.execute('''CREATE TABLE IF NOT EXISTS passkey_test_answers (
            id INTEGER PRIMARY KEY, tournament_id INTEGER NOT NULL, model_id INTEGER NOT NULL,
            model_name TEXT NOT NULL, question_no INTEGER NOT NULL, question TEXT NOT NULL,
            status TEXT NOT NULL, answer TEXT NOT NULL DEFAULT '', elapsed_seconds REAL,
            created_at TEXT NOT NULL, UNIQUE(tournament_id,model_id,question_no))''')
        tournament_cols = {row[1] for row in c.execute('PRAGMA table_info(tournaments)')}
        if 'resume_blocked' not in tournament_cols:
            c.execute('ALTER TABLE tournaments ADD COLUMN resume_blocked INTEGER NOT NULL DEFAULT 0')
        tournament_auto_resume.capture(c)
        c.execute("UPDATE tournaments SET status='stopped',resume_blocked=0 WHERE status='running' AND id IN (SELECT tournament_id FROM tournament_checkpoints)")
        c.execute("UPDATE tournaments SET status='failed',resume_blocked=1 WHERE status='running' AND id NOT IN (SELECT tournament_id FROM tournament_checkpoints)")
        passkey_cols={r[1] for r in c.execute('PRAGMA table_info(passkey_test_answers)')}
        if 'question_fingerprint' not in passkey_cols:
            c.execute('ALTER TABLE passkey_test_answers ADD COLUMN question_fingerprint TEXT')
        # Backfill historical answers by their stored exact question text.
        for answer_id, question in c.execute('SELECT id,question FROM passkey_test_answers WHERE question_fingerprint IS NULL').fetchall():
            c.execute('UPDATE passkey_test_answers SET question_fingerprint=? WHERE id=?',
                      (passkey_test.question_fingerprint(question),answer_id))
        for name, declaration in (
            ('tournament_id', 'INTEGER'), ('pairing_id', 'INTEGER'),
            ('move_times_json', "TEXT NOT NULL DEFAULT '[]'"),
            ('inference_metadata_json', "TEXT NOT NULL DEFAULT '{}'"),
            ('adjudication_status', "TEXT NOT NULL DEFAULT 'not_applicable'"),
            ('adjudication_json', "TEXT NOT NULL DEFAULT '{}'"),
            ('failure_reason', 'TEXT'), ('failure_fen', 'TEXT'),
            ('failure_color', 'TEXT'), ('failure_side_to_move', 'TEXT'),
            ('failure_model_id', 'INTEGER')
        ):
            if name not in cols:
                c.execute(f'ALTER TABLE games ADD COLUMN {name} {declaration}')
    hf_candidate_downloads.init_db(DB)
    remote_worker_version_reports.initialize_version_reports(DB)
    remote_worker_update_events.initialize_update_events(DB)


def _hf_download_planner_loop():
    while True:
        try:
            plan = hf_candidate_downloads.refresh_plan()
            print(f"HF download planner refreshed: {plan['summary']}", flush=True)
        except Exception as exc:
            print(f"HF download planner refresh failed: {exc}", flush=True)
        time.sleep(900)

def _failure_pgn(white_name, black_name, move_records, result, termination, initial_fen=None, *, variant='elimination'):
    start_board = (EliminationBoard(initial_fen) if initial_fen else EliminationBoard()) if variant == 'elimination' else chess.Board(initial_fen or chess.STARTING_FEN)
    game = chess.pgn.Game.from_board(start_board)
    game.headers['Event'] = 'Local AI Chess Arena'
    game.headers['White'] = white_name
    game.headers['Black'] = black_name
    game.headers['Result'] = result
    game.headers['Termination'] = termination
    node = game
    for record in move_records:
        move = chess.Move.from_uci(record['uci'])
        if move not in node.board().legal_moves:
            break
        node = node.add_variation(move)
    return str(game)


def _persist_failed_game(tournament_id, pairing, white, black, game_started, exc, decision):
    """Persist the failure snapshot and the optional adjudicated result exactly once."""
    adjudicated = decision.get('status') == 'adjudicated'
    result = ('1-0' if decision.get('winner_color') == 'white' else '0-1') if adjudicated else 'failed'
    winner_id = (white['model_id'] if decision.get('winner_color') == 'white'
                 else black['model_id']) if adjudicated else None
    pairing_status = 'completed' if adjudicated else 'failed'
    moves = list(getattr(exc, 'move_records', []) or [])
    times = list(getattr(exc, 'move_times', []) or [])
    pgn_result = result if adjudicated else '*'
    pgn = _failure_pgn(white['name'], black['name'], moves, pgn_result,
                       'Adjudication' if adjudicated else 'Unresolved failure',
                       variant=getattr(exc, 'variant', 'elimination'))
    ended = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
    average = round(sum(times) / len(times), 4) if times else 0.0
    attempts = list(getattr(exc, 'uci_attempts', []) or [])
    illegal_attempts = sum(1 for item in attempts
                           if item.get('classification') == 'illegal_uci')
    try:
        side_to_move = 'white' if EliminationBoard(getattr(exc, 'fen', None)).turn == chess.WHITE else 'black'
    except (ValueError, TypeError):
        side_to_move = None
    with sqlite3.connect(DB, timeout=10) as db:
        db.execute('BEGIN IMMEDIATE')
        existing = db.execute('SELECT id FROM games WHERE tournament_id=? AND pairing_id=?',
                               (tournament_id, pairing['id'])).fetchone()
        if existing:
            game_id = existing[0]
        else:
            cur = db.execute("""INSERT INTO games(
                started_at,ended_at,white_model,black_model,result,pgn,move_count,
                illegal_attempts,avg_move_seconds,tournament_id,pairing_id,
                move_times_json,inference_metadata_json,adjudication_status,
                adjudication_json,failure_reason,failure_fen,failure_color,
                failure_side_to_move,failure_model_id
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (game_started, ended, white['name'], black['name'], result, pgn,
                 len(moves), illegal_attempts, average, tournament_id, pairing['id'],
                 json.dumps(times), json.dumps(moves, ensure_ascii=False),
                 'adjudicated' if adjudicated else 'unresolved',
                 json.dumps(decision, ensure_ascii=False), str(exc)[:1000],
                 getattr(exc, 'fen', None), getattr(exc, 'color', None),
                 side_to_move, getattr(exc, 'model_id', None)))
            game_id = cur.lastrowid
        db.execute("""UPDATE tournament_pairings
            SET status=?,game_id=?,winner_model_id=? WHERE id=?""",
            (pairing_status, game_id, winner_id, pairing['id']))
        db.execute('DELETE FROM tournament_checkpoints WHERE tournament_id=?', (tournament_id,))
        db.commit()
    return {'game_id': game_id, 'result': result, 'winner_model_id': winner_id,
            'adjudicated': adjudicated, 'adjudication': decision,
            'moves': moves, 'move_times': times, 'fen': getattr(exc, 'fen', None),
            'avg_move_seconds': average, 'pgn': pgn}


def llm_health():
    """Report health of an already-running local inference server."""
    try:
        req = urllib.request.Request('http://127.0.0.1:8088/health')
        with urllib.request.urlopen(req, timeout=2) as r:
            return r.status == 200
    except Exception:
        return False


def llm_runtime_available():
    """Check whether the lazy-start runtime executable is present and executable."""
    try:
        binary = Path(engine_runner.LLAMAFILE)
        return binary.is_file() and bool(binary.stat().st_mode & 0o111)
    except OSError:
        return False


def ask_model(model, b):
    legal = [m.uci() for m in b.legal_moves]
    system_prompt = (
        'Jesteś zawodnikiem w Szachach Eliminacyjnych (King-Capture Chess). '
        'You are playing Elimination Chess. Capture the opposing king to win; check/checkmate do not restrict moves or end the game. '
        'Wybierz dokładnie jeden ruch z listy LEGAL MOVES. Choose exactly one move from LEGAL MOVES. '
        'Zwróć wyłącznie jeden ruch UCI, bez wyjaśnienia. Return exactly one UCI move and no explanation.'
    )
    prompt = (
        'Wybierz jeden ruch z listy. Select one move from the list.' + '\n'
        f'FEN: {b.fen()}\nLEGAL MOVES: {", ".join(legal)}\nMOVE:'
    )
    payload = json.dumps({
        'messages': [{'role': 'system', 'content': system_prompt},
                     {'role': 'user', 'content': prompt}],
        'temperature': 0, 'max_tokens': 16, 'stream': False,
        'chat_template_kwargs': {'enable_thinking': False},
        'grammar': engine_runner.LlamafileRuntime._uci_grammar(legal),
    }).encode()
    req = urllib.request.Request(LLM, data=payload, headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=None) as r:
        data = json.loads(r.read().decode())
    content = data['choices'][0]['message'].get('content', '')
    candidate = content.strip().lower()
    if not re.fullmatch(r'[a-h][1-8][a-h][1-8][qrbn]?', candidate):
        raise ValueError('Model nie zwrócił ruchu UCI: ' + repr(content[:120]))
    move = chess.Move.from_uci(candidate)
    if move not in b.legal_moves:
        raise ValueError('Model zwrócił nielegalny ruch: ' + move.uci())
    return move


def finish_game():
    global running
    outcome = board.outcome(claim_draw=True)
    if not outcome:
        return
    running = False
    game = chess.pgn.Game.from_board(board)
    game.headers['Event'] = 'Local AI Chess Arena prototype'
    game.headers['White'] = active_model() or 'unknown'
    game.headers['Black'] = active_model() or 'unknown'
    game.headers['Result'] = outcome.result()
    with sqlite3.connect(DB) as c:
        c.execute('INSERT INTO games(started_at,ended_at,white_model,black_model,result,pgn,move_count,illegal_attempts,avg_move_seconds) VALUES(?,?,?,?,?,?,?,?,?)',
                  (time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(started_at)),
                   time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                   active_model() or 'unknown', active_model() or 'unknown', outcome.result(),
                   str(game), len(moves), illegal_moves,
                   sum(timings)/len(timings) if timings else 0.0))



def _version_path(version):
    if not version or version['license_verified'] != 1 or version['status'] != 'downloaded' or not version['filename']:
        raise RuntimeError('Wersja modelu nie ma zatwierdzonej licencji lub pobranego pliku')
    if version['managed_copy'] != 1:
        raise RuntimeError('Arena odrzuca pliki spoza własnego katalogu managed-models')
    base = model_store.MANAGED_DIR
    path = (base / version['filename']).resolve()
    if path.parent != base.resolve() or not path.is_file() or path.suffix.lower() != '.gguf':
        raise RuntimeError(f'Brak bezpiecznego pliku GGUF dla wersji {version["id"]}')
    expected_size = version.get('size_bytes')
    expected_sha256 = version.get('sha256')
    if not isinstance(expected_size, int) or expected_size <= 0 or not expected_sha256:
        raise RuntimeError(f'Brak kompletnego manifestu integralności dla wersji {version["id"]}')
    digest = hashlib.sha256()
    actual_size = 0
    with path.open('rb') as model_file:
        for chunk in iter(lambda: model_file.read(1024 * 1024), b''):
            actual_size += len(chunk)
            digest.update(chunk)
    if actual_size != expected_size or digest.hexdigest().lower() != str(expected_sha256).lower():
        raise RuntimeError(f'Plik GGUF wersji {version["id"]} nie zgadza się z manifestem SHA-256/rozmiaru; model nie zostanie uruchomiony')
    return path


def _version_record(version_id):
    with league.connect() as c:
        row = c.execute("SELECT v.*,m.name,m.active FROM model_versions v JOIN league_models m ON m.id=v.model_id WHERE v.id=?", (version_id,)).fetchone()
    if row is None or not row['active']:
        raise RuntimeError(f'Nieaktywna lub nieznana wersja modelu: {version_id}')
    if row['license_verified'] != 1 or not row['filename'] or not row['source'] or not row['sha256'] or not row['size_bytes']:
        raise RuntimeError(f'Wersja {version_id} nie ma kompletnego, zweryfikowanego manifestu pobrania')
    if row['draft_filename'] and (not row['draft_sha256'] or not row['draft_size_bytes'] or not row['draft_download_url'] or not row['draft_source_path']):
        raise RuntimeError(f'Wersja {version_id} ma niekompletny manifest modelu draft')
    return dict(row)


def _asset_progress(on_status, version, kind, stage, received=None, total=None):
    if on_status is None:
        return
    messages = {'model_downloading': 'Pobieranie GGUF',
                'model_verifying': 'Weryfikacja GGUF',
                'model_asset_ready': 'Plik GGUF gotowy'}
    on_status(stage, messages[stage], model=version['name'], asset_kind=kind,
              download_received_bytes=received, download_total_bytes=total)


def _ensure_version_file(version_id, on_status=None):
    """Fetch a missing GGUF on demand, then verify it against the pinned manifest."""
    version = _version_record(version_id)
    approval = model_store.read_version_admission(version_id)
    if approval is not None and (version['sha256'], version['size_bytes']) != (
        approval['sha256'], approval['size_bytes'],
    ):
        raise ValueError('Metadane GGUF zmieniły się przed weryfikacją pliku')
    expected = model_store.MANAGED_DIR / version['filename']
    if not expected.is_file():
        try:
            metadata = json.loads(version.get('metadata_json') or '{}')
        except (TypeError, json.JSONDecodeError) as exc:
            raise RuntimeError(f'Nie można odczytać manifestu wersji {version_id}') from exc
        url = metadata.get('download_url')
        revision = metadata.get('revision')
        source_path = metadata.get('source_path') or version['filename']
        if not url and not str(version['source']).startswith('https://huggingface.co/') and str(version['source']).lower().endswith('.gguf'):
            # Non-HF direct GGUF URLs remain supported with the same pinned size/hash checks.
            url = version['source']
        if not isinstance(url, str) or not url.startswith('https://'):
            raise RuntimeError(f'Wersja {version_id} nie ma bezpiecznego URL HTTPS')
        if str(version['source']).startswith('https://huggingface.co/'):
            if (not isinstance(revision, str) or not re.fullmatch(r'[0-9a-fA-F]{40}', revision) or
                    f'/resolve/{revision}/' not in url or not url.endswith('/' + source_path)):
                raise RuntimeError(f'Wersja {version_id} nie ma URL przypiętego do pełnego commita Hugging Face')
        elif url != version['source']:
            raise RuntimeError(f'URL pobrania wersji {version_id} nie zgadza się ze źródłem rejestru')
        kwargs = {}
        if on_status is not None:
            kwargs['on_progress'] = lambda received, total: _asset_progress(
                on_status, version, 'target', 'model_downloading', received, total)
        model_store.download_version(
            version_id, url, version['filename'], version['sha256'],
            version['size_bytes'], True, **kwargs
        )
        version = _version_record(version_id)
    if version['managed_copy'] != 1 or expected.resolve().parent != model_store.MANAGED_DIR.resolve():
        raise RuntimeError('Plik GGUF nie jest oznaczoną kopią zarządzaną przez Arenę')
    _asset_progress(on_status, version, 'target', 'model_verifying')
    path = str(_version_path(version))
    if model_store.read_version_admission(version_id) != approval:
        raise ValueError('Decyzja dopuszczenia zmieniła się podczas weryfikacji GGUF')
    _asset_progress(on_status, version, 'target', 'model_asset_ready')
    return path


def _ensure_version_assets(version_id, on_status=None):
    """Fetch missing target/draft files only when a game actually needs them."""
    asset_approval = model_store.read_version_assets_admission(version_id)
    target_path = _ensure_version_file(version_id, on_status=on_status)
    version = _version_record(version_id)
    draft_path = None
    if version.get('draft_filename'):
        if str(version['source']).startswith('https://huggingface.co/'):
            prefix = version['source'].rstrip('/') + '/resolve/'
            draft_url = version.get('draft_download_url') or ''
            remainder = draft_url[len(prefix):] if draft_url.startswith(prefix) else ''
            draft_revision, separator, draft_path = remainder.partition('/')
            if (not re.fullmatch(r'[0-9a-fA-F]{40}', draft_revision) or not separator or
                    draft_path != version.get('draft_source_path')):
                raise RuntimeError('Plik draft nie ma URL przypiętego do pełnego commita Hugging Face')
        expected = model_store.MANAGED_DIR / version['draft_filename']
        if not expected.is_file():
            kwargs = {}
            if on_status is not None:
                kwargs['on_progress'] = lambda received, total: _asset_progress(
                    on_status, version, 'draft', 'model_downloading', received, total)
            model_store.download_draft_version(
                version_id, version['draft_download_url'], version['draft_filename'],
                version['draft_sha256'], version['draft_size_bytes'], True, **kwargs
            )
            version = _version_record(version_id)
        if version['draft_managed_copy'] != 1 or expected.resolve().parent != model_store.MANAGED_DIR.resolve():
            raise RuntimeError('Plik draft nie jest oznaczoną kopią zarządzaną przez Arenę')
        _asset_progress(on_status, version, 'draft', 'model_verifying')
        digest = hashlib.sha256()
        actual_size = 0
        with expected.open('rb') as draft_file:
            for chunk in iter(lambda: draft_file.read(1024 * 1024), b''):
                actual_size += len(chunk); digest.update(chunk)
        if actual_size != version['draft_size_bytes'] or digest.hexdigest().lower() != version['draft_sha256'].lower():
            raise RuntimeError('Plik draft nie zgadza się z manifestem SHA-256/rozmiaru')
        draft_path = str(expected)
        _asset_progress(on_status, version, 'draft', 'model_asset_ready')
    if model_store.read_version_assets_admission(version_id) != asset_approval:
        raise ValueError('Decyzja lub manifest zmieniły się podczas przygotowania zestawu GGUF')
    return {'path': target_path, 'draft_path': draft_path}


def cleanup_unneeded_models(keep_version_ids=()):
    # A separate admission-elimination tournament can run while its parent is
    # stopped. Preserve cached assets required by every pending/resumable event.
    keep = {int(value) for value in keep_version_ids}
    keep.update(league.tournament_required_version_ids())
    with league.connect() as c:
        rows = c.execute("SELECT id FROM model_versions WHERE (managed_copy=1 AND filename IS NOT NULL) OR (draft_managed_copy=1 AND draft_filename IS NOT NULL) ORDER BY id").fetchall()
    removed = []
    for row in rows:
        if row['id'] in keep:
            continue
        try:
            removed.append(model_store.cleanup_version(row['id']))
        except (PermissionError, RuntimeError, FileNotFoundError):
            continue
    return removed


def _prepare_single_model(player, on_status=None):
    model_store.MANAGED_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    version_id = player['version_id']
    version = _version_record(version_id)
    expected = model_store.MANAGED_DIR / version['filename']
    required_bytes = 0 if expected.is_file() else int(version['size_bytes'])
    if version['draft_filename'] and not (model_store.MANAGED_DIR / version['draft_filename']).is_file():
        required_bytes += int(version['draft_size_bytes'])
    if on_status is not None:
        on_status('storage_check', 'Sprawdzanie miejsca na modele')
    usage = shutil.disk_usage(model_store.MANAGED_DIR)
    if usage.free < required_bytes + model_store.MIN_FREE_MARGIN:
        raise OSError('Za mało miejsca na model i jego draft do testu tej partii; turniej pozostaje możliwy do wznowienia')
    try:
        return _ensure_version_assets(version_id, on_status=on_status)
    except Exception:
        raise


def _prepare_game_models(white, black, on_status=None):
    model_store.MANAGED_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    needed = {white['version_id'], black['version_id']}
    versions = [_version_record(value) for value in (white['version_id'], black['version_id'])]
    required_bytes = sum((int(v['size_bytes']) if not (model_store.MANAGED_DIR / v['filename']).is_file() else 0) +
                         (int(v['draft_size_bytes'] or 0) if v['draft_filename'] and not (model_store.MANAGED_DIR / v['draft_filename']).is_file() else 0)
                         for v in versions)
    if on_status is not None:
        on_status('storage_check', 'Sprawdzanie miejsca na modele')
    usage = shutil.disk_usage(model_store.MANAGED_DIR)
    if usage.free < required_bytes + model_store.MIN_FREE_MARGIN:
        raise OSError('Za mało miejsca na modele potrzebne w tej partii; turniej pozostaje możliwy do wznowienia')
    prepared = []
    for player in (white, black):
        prepared.append(_ensure_version_assets(player['version_id'], on_status=on_status))
    return prepared


def _prepare_game_execution_assets(white, black, *, phone_inference_enabled=False, on_status=None):
    """Avoid downloading large GGUF files onto the VPS in phone-only mode.

    Arena still validates registry SHA, model eligibility and checkpoint.
    The on-phone model runtime is solely responsible for actual inference.
    When phone mode is off, retain the original local model lifecycle.
    """
    if phone_inference_enabled:
        for player in (white, black):
            digest = player.get('model_sha256')
            if not isinstance(digest, str) or not re.fullmatch(r'[0-9a-f]{64}', digest):
                raise ValueError('Phone inference requires pinned GGUF SHA-256')
        return ({'path': None, 'draft_path': None},
                {'path': None, 'draft_path': None})
    return _prepare_game_models(white, black, on_status=on_status)


def _engine_kwargs(engine):
    """#869: name the engine only when it is not the legacy default."""
    return {} if engine == 'llama.cpp' else {'engine_id': engine}


def _require_phone_pair_ready(delivery, white, black, variant):
    """Recheck the selected pair before reserving a new checkpoint."""
    from remote_worker_phone_move_provider import required_readiness
    if variant not in ('standard', 'elimination'):
        raise ValueError('Nieznany wariant partii')
    for player in (white, black):
        try:
            protocol, engine = required_readiness(player.get('engine_id', 'llama.cpp'), variant)
        except ValueError as exc:
            raise RuntimeError(f"Silnik {player['name']} nie jest dostępny na telefonach") from exc
        if delivery.find_ready_worker(player.get('model_sha256'), protocol, **_engine_kwargs(engine)) is None:
            raise tournament_start_requests.PhonesNotReady(
                f"Brak gotowego telefonu dla {player['name']} z protokołem v{protocol} ({engine})")


PHONE_LOST_MESSAGE = ('Turniej wstrzymany: telefon nie dokończył ruchu mimo ponawiania. '
                      'Zapisane ruchy zostają. Sprawdź telefon i naciśnij Wznów.')


def _prepare_phone_models(digests):
    """#1043: fetch or select the models a waiting tournament needs (off by default)."""
    try:
        worker_model_sync.prepare(DB, digests)
    except Exception as error:  # e.g. a locked database; the next call tries again
        print(f'Phone model preparation failed: {type(error).__name__}: {error}', flush=True)


class _PhoneWaker:
    """#1040: panel command Start for a silent phone while the tournament runs."""
    SILENT_SECONDS = 120

    def __init__(self, tournament_id, *, clock=time.monotonic):
        self.tournament_id = tournament_id
        self.clock = clock
        self.job = None

    def assigned(self, job_id, player):
        """Called repeatedly while a phone holds this job and has not answered."""
        if self.job is None or self.job[0] != job_id:
            self.job = (job_id, self.clock())
        elif self.clock() - self.job[1] >= self.SILENT_SECONDS:
            self.wake([player])

    def wake(self, players):
        _prepare_phone_models([player.get('model_sha256') for player in players])
        try:
            tournament_auto_resume.wake_phones(
                DB, self.tournament_id, models=[player.get('model_sha256') for player in players])
        except Exception as error:  # e.g. a locked database; the next call tries again
            print(f'Phone wake-up failed: {type(error).__name__}: {error}', flush=True)


def _wait_for_phone_pair(delivery, white, black, variant, *, clock=time.monotonic, on_wait=lambda: None):
    """Give the phones of the next game time to report ready. False = stop requested."""
    deadline = clock() + tournament_start_requests.TTL_SECONDS
    announced = False
    while True:
        try:
            _require_phone_pair_ready(delivery, white, black, variant)
            return True
        except tournament_start_requests.PhonesNotReady as exc:
            if clock() >= deadline:
                raise
            if not announced:
                set_live('waiting_for_phones', str(exc) + '. Partia zacznie się, gdy telefon zgłosi gotowość.')
                announced = True
        on_wait()
        if tournament_stop_event.wait(tournament_start_requests.POLL_SECONDS):
            return False


def live_moves_snapshot(move):
    with live_lock:
        previous = list(live_status.get('moves') or [])
    previous.append(dict(move))
    return previous[-200:]


def _passkey_test_applies(player, phone_inference_enabled):
    """The Passkey check runs on the VPS runtime, so it only fits models that play there.

    With phone inference every move is computed on a phone; asking the same model
    on the VPS CPU first can hold a game back for an hour. The nord pack never runs
    on the VPS. Phone moves are still validated per job.
    """
    return not phone_inference_enabled and player.get('engine_id') != 'nord'


def _registry_display_name_for_runtime_model(model_label, names_by_filename):
    """Translate runtime file labels to the canonical registry display name."""
    if not model_label:
        return None
    return names_by_filename.get(Path(str(model_label)).name)


def _registry_runtime_message(message, names_by_filename):
    """Replace any runtime filename embedded in status text with its registry name."""
    for filename, display_name in names_by_filename.items():
        message = message.replace(filename, display_name)
    return message


def _resolve_pairing_players(players, pairing):
    """Resolve the exact registry entrants assigned to the white/black sides."""
    white_id = pairing.get('white_model_id')
    black_id = pairing.get('black_model_id')
    if white_id == black_id:
        raise RuntimeError('Nieprawidłowa para turniejowa: model nie może grać przeciwko samemu sobie')
    white = players.get(white_id)
    black = players.get(black_id)
    if not white or not black:
        raise RuntimeError('Brak wersji zawodnika przypisanej do pary turniejowej')
    return white, black


def _phone_player_decision_id(db, player):
    """Pin new phone assignments to the exact Arena-selected admission.

    This is internal player metadata, not a checkpoint migration or a
    replacement for assignment-time validation on the coordinator connection.
    """
    if not db.in_transaction:
        raise ValueError("Phone admission requires an active Arena snapshot")
    approval = model_allowlist.resolve_admitted_artifact(
        db, model_id=player["model_id"], version_id=player["version_id"],
        scope="PURE_AI",
    )
    if approval["sha256"] != player.get("model_sha256"):
        raise ValueError("Arena player does not match the admitted artifact")
    if "decision_id" in player and (
        type(player["decision_id"]) is not int or player["decision_id"] != approval["decision_id"]
    ):
        raise ValueError("Arena player admission decision changed")
    return approval["decision_id"]


class TournamentPreflightError(RuntimeError):
    """Tournament cannot start until every entrant is independently ready."""


class TournamentPhonesNotReadyError(TournamentPreflightError, tournament_start_requests.PhonesNotReady):
    """Everything is in order except that a phone is not ready right now."""


def tournament_preflight(tournament_id):
    """Check metadata, license decision, and runtime; local weights are lazy-cached."""
    with league.connect() as connection:
        connection.execute('BEGIN')
        entries = league.tournament_entry_status(tournament_id, db=connection)
        try:
            admission = {item['model_id']: item for item in
                         model_allowlist.load_allowlist(connection)['models']}
            allowlist_error = None
        except (model_allowlist.AllowlistError, OSError, ValueError) as exc:
            admission = {}
            allowlist_error = str(exc)
        tournament = connection.execute('SELECT format FROM tournaments WHERE id=?',
                                         (tournament_id,)).fetchone()
    tournament_format = tournament['format'] if tournament else ''
    # The VPS needs Llamafile only for local model execution. Explicitly
    # selected phone mode requires a freshly ready on-device model for every
    # entrant instead. No silent fallback to the VPS runner.
    phone_mode = os.environ.get('ARENA_PHONE_INFERENCE_ENABLED') == '1'
    if phone_mode:
        from remote_worker_inference_delivery import WorkerInferenceDelivery
        phone_delivery = WorkerInferenceDelivery(DB)
        protocol_error = None
        required_protocol = None
        try:
            checkpoint = tournament_checkpoint.load(DB, tournament_id)
            variant = checkpoint.get('variant', 'standard') if checkpoint is not None else 'elimination'
            if variant not in ('standard', 'elimination'):
                raise ValueError('Nieznany wariant checkpointu')
            required_protocol = 3 if variant == 'elimination' else 2
        except (ValueError, OSError, sqlite3.Error) as exc:
            protocol_error = 'Nie można ustalić wariantu partii: ' + str(exc)
        runtime_available = protocol_error is None
    else:
        # The local runner starts Llamafile only after preflight succeeds.
        # Requiring /health here would deadlock the lazy-start lifecycle.
        runtime_available = llm_runtime_available()
    blocked = []
    only_phones = True
    for entry in entries:
        reasons = list(entry['blockers'])
        phone_not_ready = False
        if phone_mode:
            try:
                model = _version_record(entry['version_id'])
                sha = model.get('sha256')
                if protocol_error is not None:
                    raise ValueError(protocol_error)
                from remote_worker_phone_move_provider import player_engine, required_readiness
                protocol, engine = required_readiness(
                    player_engine(model.get('runtime')),
                    'elimination' if required_protocol == 3 else 'standard')
                if phone_delivery.find_ready_worker(sha, protocol, **_engine_kwargs(engine)) is None:
                    raise ValueError('no ready matching phone')
            except (KeyError, TypeError, ValueError, RuntimeError, OSError, sqlite3.Error):
                reasons.append(protocol_error or f'brak gotowego telefonu z wymaganym lokalnym modelem i protokołem v{required_protocol}')
                runtime_available = False
                phone_not_ready = protocol_error is None
        if allowlist_error is not None:
            reasons.append('nie można zweryfikować allowlisty: ' + allowlist_error)
        else:
            reasons.extend(model_allowlist.tournament_admission_blockers(
                admission.get(entry['model_id']), model_id=entry['model_id'], version_id=entry.get('version_id'),
                repo_id=entry.get('repo_id'), revision=entry.get('revision'),
                license_name=entry.get('license'),
                license_verified=entry.get('license_verified') is True,
                tournament_format=tournament_format))
        if not phone_mode and not runtime_available:
            reasons.append('lokalny runtime Llamafile jest niedostępny')
        if not phone_mode:
            try:
                if _version_record(entry['version_id']).get('runtime') == 'nord':
                    # #869: the nord pack never runs on the VPS.
                    reasons.append('silnik nord działa tylko na telefonie (tryb telefonów wyłączony)')
            except (KeyError, TypeError, RuntimeError, OSError, sqlite3.Error):
                pass
        entry['runtime_available'] = runtime_available
        entry['download_on_demand'] = bool(
            not reasons and entry.get('download_on_demand') and
            entry.get('manifest_ready') and entry.get('license_verified'))
        entry['draft_download_on_demand'] = bool(
            not reasons and entry.get('draft_download_on_demand'))
        entry['blockers'] = reasons
        entry['ready_to_start'] = not reasons
        if reasons:
            only_phones = only_phones and phone_not_ready and len(reasons) == 1
            blocked.append({'model_id': entry['model_id'], 'name': entry['name'],
                            'reasons': reasons})
    return {'tournament_id': tournament_id, 'ready': not blocked,
            'runtime_available': runtime_available, 'entrants': entries,
            'blocked': blocked, 'only_phones_missing': bool(blocked) and only_phones}


def _preflight_error_message(preflight):
    details = []
    for item in preflight['blocked']:
        details.append(item['name'] + ': ' + ', '.join(item['reasons']))
    return 'Preflight zablokował start turnieju. ' + '; '.join(details)


def _tournament_checkpoint_payload(tournament_id, pairing, white, black, game_started,
                                   moves, move_times, fen, phase='game', *, variant='elimination'):
    with league.connect() as c:
        tournament = c.execute('SELECT * FROM tournaments WHERE id=?', (tournament_id,)).fetchone()
        if tournament is None:
            raise RuntimeError('Nie znaleziono turnieju do checkpointu')
        entries = c.execute('''SELECT e.model_id,e.version_id,m.name,m.format,m.active FROM tournament_entries e JOIN league_models m ON m.id=e.model_id WHERE e.tournament_id=? ORDER BY e.model_id''', (tournament_id,)).fetchall()
        schedule = c.execute('''SELECT id,white_model_id,black_model_id,leg,stage,round_no,match_no,status,game_id,winner_model_id FROM tournament_pairings WHERE tournament_id=? ORDER BY id''', (tournament_id,)).fetchall()
    return {
        'schema_version': tournament_checkpoint.SCHEMA_VERSION,
        'variant': variant,
        'tournament_id': int(tournament_id),
        'phase': phase,
        'tournament': dict(tournament),
        'entries': [dict(row) for row in entries],
        'schedule': [dict(row) for row in schedule],
        'pairing': {'id': int(pairing['id']), 'stage': pairing.get('stage', 'league'),
                    'white_model_id': int(pairing['white_model_id']),
                    'black_model_id': int(pairing['black_model_id'])},
        'white': {'model_id': int(white['model_id']), 'name': white['name'],
                  'version_id': white.get('version_id'),
                  'model_sha256': white.get('model_sha256'),
                  'draft_sha256': white.get('draft_sha256'),
                  'base_inference': white.get('base_inference'),
                  'inference': white.get('inference')},
        'black': {'model_id': int(black['model_id']), 'name': black['name'],
                  'version_id': black.get('version_id'),
                  'model_sha256': black.get('model_sha256'),
                  'draft_sha256': black.get('draft_sha256'),
                  'base_inference': black.get('base_inference'),
                  'inference': black.get('inference')},
        'game_started': game_started,
        'moves': [dict(move) for move in moves],
        'move_times': [float(value) for value in move_times],
        'fen': fen,
        'side_to_move': 'white' if fen.split(' ')[1] == 'w' else 'black',
        'updated_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
    }


def _validate_tournament_checkpoint(tournament_id, checkpoint, pairing, white, black):
    if checkpoint.get('phase') != 'game':
        raise ValueError('Checkpoint nie wskazuje aktywnej partii; wznowienie zablokowane')
    if checkpoint.get('variant', 'standard') not in ('standard', 'elimination'):
        raise ValueError('Unknown chess variant')
    saved = checkpoint.get('pairing') or {}
    expected = (int(pairing['id']), pairing.get('stage', 'league'),
                int(pairing['white_model_id']), int(pairing['black_model_id']))
    actual = (int(saved.get('id', -1)), saved.get('stage', 'league'),
              int(saved.get('white_model_id', -1)), int(saved.get('black_model_id', -1)))
    if actual != expected:
        raise ValueError('Checkpoint dotyczy innej pary; wznowienie zablokowane')
    for color, player in (('white', white), ('black', black)):
        saved_player = checkpoint.get(color) or {}
        for field in ('model_id', 'name', 'version_id', 'model_sha256', 'draft_sha256', 'base_inference', 'inference'):
            if saved_player.get(field) != player.get(field):
                raise ValueError('Konfiguracja zawodnika różni się od checkpointu; wznowienie zablokowane')
    if len(checkpoint.get('moves') or []) != len(checkpoint.get('move_times') or []):
        raise ValueError('Checkpoint ma niespójne czasy i historię ruchów')
    fen = checkpoint.get('fen')
    if not isinstance(fen, str) or len(fen.split()) != 6:
        raise ValueError('Checkpoint nie zawiera poprawnej pozycji FEN')
    if checkpoint.get('side_to_move') != ('white' if fen.split()[1] == 'w' else 'black'):
        raise ValueError('Strona na ruchu nie zgadza się z pozycją checkpointu')
    with league.connect() as c:
        current_tournament = c.execute('SELECT * FROM tournaments WHERE id=?', (tournament_id,)).fetchone()
        if current_tournament is None:
            raise ValueError('Turniej checkpointu nie istnieje; wznowienie zablokowane')
        current_entries = c.execute('SELECT e.model_id,e.version_id,m.name,m.format,m.active FROM tournament_entries e JOIN league_models m ON m.id=e.model_id WHERE e.tournament_id=? ORDER BY e.model_id', (tournament_id,)).fetchall()
        current_schedule = c.execute('SELECT id,white_model_id,black_model_id,leg,stage,round_no,match_no,status,game_id,winner_model_id FROM tournament_pairings WHERE tournament_id=? ORDER BY id', (tournament_id,)).fetchall()
    saved_tournament = checkpoint.get('tournament') or {}
    for field in ('id', 'name', 'format', 'rules_version', 'qualification_percent', 'created_at'):
        if saved_tournament.get(field) != current_tournament[field]:
            raise ValueError('Konfiguracja turnieju różni się od checkpointu; wznowienie zablokowane')
    saved_entries = checkpoint.get('entries') or []
    current_entries = [dict(row) for row in current_entries]
    current_entries_by_id = {int(row['model_id']): row for row in current_entries}
    saved_entry_ids = {int(row['model_id']) for row in saved_entries}
    if any(current_entries_by_id.get(int(row['model_id'])) != row for row in saved_entries):
        raise ValueError('Istniejący uczestnik lub jego przypisana wersja różni się od checkpointu; wznowienie zablokowane')
    appended_entries = [row for row in current_entries if int(row['model_id']) not in saved_entry_ids]
    appended_ids = {int(row['model_id']) for row in appended_entries}
    if appended_ids:
        with league.connect() as c:
            qualified_ids = {int(row[0]) for row in c.execute(
                "SELECT model_id FROM tournament_admission_results WHERE parent_tournament_id=? AND outcome='qualified'",
                (tournament_id,)).fetchall()}
        if not appended_ids <= qualified_ids:
            raise ValueError('Checkpoint nie dopuszcza uczestników dodanych poza zatwierdzoną eliminacją')
    saved_schedule = checkpoint.get('schedule') or []
    current_schedule = [dict(row) for row in current_schedule]
    current_schedule_by_id = {int(row['id']): row for row in current_schedule}
    saved_schedule_ids = {int(row['id']) for row in saved_schedule}
    if not saved_schedule_ids <= set(current_schedule_by_id):
        raise ValueError('Istniejące parowanie zniknęło z harmonogramu; wznowienie zablokowane')
    for original_saved_row in saved_schedule:
        saved_row = dict(original_saved_row)
        current_row = current_schedule_by_id[int(saved_row['id'])]
        if saved_row.get('id') == int(pairing['id']):
            # A crash may occur between the durable initial checkpoint and the
            # pending→running DB transition. This one status transition is safe.
            if saved_row.get('status') not in ('pending', 'running') or current_row.get('status') not in ('pending', 'running'):
                raise ValueError('Status aktywnej pary różni się od checkpointu; wznowienie zablokowane')
            saved_row = {**saved_row, 'status': current_row.get('status')}
        if saved_row != current_row:
            raise ValueError('Istniejące parowanie różni się od checkpointu; wznowienie zablokowane')
    appended_pairings = [row for row in current_schedule if int(row['id']) not in saved_schedule_ids]
    for row in appended_pairings:
        if (row.get('stage') != 'league' or row.get('status') != 'pending' or
                row.get('game_id') is not None or row.get('winner_model_id') is not None or
                not ({int(row['white_model_id']), int(row['black_model_id'])} & appended_ids)):
            raise ValueError('Nowy wpis harmonogramu nie jest bezpiecznym, oczekującym parowaniem dopuszczonego zawodnika')



def _select_tournament_pairing(tournament_id, draft_enabled):
    """Select the checkpointed pair first, whether pending or already running."""
    with league.connect() as c:
        c.execute('BEGIN')
        checkpoint = tournament_checkpoint.load_from_connection(c, tournament_id)
        priority = league.checkpointed_pairing(c, tournament_id, checkpoint)
        if priority is not None:
            return dict(priority), checkpoint
        row = league.pending_league_pairings(c, tournament_id, limit=1).fetchone()
    if row:
        return dict(row), None
    if draft_enabled:
        return league.next_draft_match(tournament_id), None
    return None, None


def _exclusive_tournament_coordinator(run):
    """Keep one coordinator owner throughout tournament checkpoint writes."""
    from functools import wraps
    from remote_worker_coordinator_lock import CoordinatorLock

    @wraps(run)
    def locked_run(*args, **kwargs):
        # The main server already holds the same flock for its lifetime.
        # flock on a second descriptor would conflict even in this process.
        process_lock = globals().get('_coordinator_lock')
        if process_lock is not None:
            if process_lock._fd is None:
                raise RuntimeError('Process coordinator lock was released')
            return run(*args, **kwargs)
        # Direct invocation (tests/CLI) still requires exclusive ownership.
        with CoordinatorLock(DB):
            return run(*args, **kwargs)
    return locked_run


@_exclusive_tournament_coordinator
def tournament_loop(tournament_id):
    global tournament_runtime, tournament_error
    # Hold the storage lifecycle lock for the full tournament: otherwise the
    # manual cleanup endpoint can unlink a model after preparation but before
    # a later turn reloads it. Downloads and cleanup use the same re-entrant lock.
    model_store.MODEL_LIFECYCLE_LOCK.acquire()
    preflight_passed = False
    cancel_watcher = None
    cancel_watcher_done = threading.Event()
    cancel_errors = []
    try:
        set_live('tournament_preflight', 'Sprawdzanie gotowości turnieju',
                 tournament_id=tournament_id, execution_phase='preflight')
        preflight = tournament_preflight(tournament_id)
        if not preflight['ready']:
            raise TournamentPreflightError(_preflight_error_message(preflight))
        preflight_passed = True
        phone_inference_enabled = os.environ.get('ARENA_PHONE_INFERENCE_ENABLED') == '1'
        with league.connect() as c:
            tournament = c.execute('SELECT * FROM tournaments WHERE id=?', (tournament_id,)).fetchone()
            if tournament is None:
                raise RuntimeError('Nie znaleziono turnieju')
            draft_enabled = tournament['rules_version'] == '2'
            entries = c.execute("SELECT e.model_id,e.version_id,m.name FROM tournament_entries e JOIN league_models m ON m.id=e.model_id WHERE e.tournament_id=?", (tournament_id,)).fetchall()
            players = {r['model_id']: {'model_id': r['model_id'], 'name': r['name'], 'version_id': r['version_id']} for r in entries}
            registry_names_by_filename = {}
            runtime_context = {'white': None, 'black': None, 'execution_phase': 'model_test'}
            budget_snapshots = league.prepare_tournament_budgets(tournament_id)
            for model_id, player in players.items():
                manifest = _version_record(player['version_id'])
                for filename_key in ('filename', 'draft_filename'):
                    filename = manifest.get(filename_key)
                    if filename:
                        registry_names_by_filename[Path(filename).name] = player['name']
                player['base_inference'] = league.normalize_inference_config(
                    json.loads(manifest.get('metadata_json') or '{}'))
                player['inference'] = dict(player['base_inference'])
                player['inference']['max_tokens'] = budget_snapshots[model_id]
                player['thinking'] = player['inference']['thinking']
                player['model_sha256'] = manifest.get('sha256')
                player['draft_sha256'] = manifest.get('draft_sha256')
                from remote_worker_phone_move_provider import player_engine
                player['engine_id'] = player_engine(manifest.get('runtime'))
            if phone_inference_enabled:
                # One admission snapshot for the new assignments; do not infer
                # or restore admission for any historical Worker lease.
                c.execute('BEGIN')
                for player in players.values():
                    player['decision_id'] = _phone_player_decision_id(c, player)
            pairings = c.execute("SELECT id,white_model_id,black_model_id FROM tournament_pairings WHERE tournament_id=? AND status='pending' AND stage='league' ORDER BY id", (tournament_id,)).fetchall()
            if any(row['white_model_id'] == row['black_model_id'] for row in pairings):
                raise RuntimeError('Nieprawidłowa para turniejowa: model nie może grać przeciwko samemu sobie')
            if not pairings and c.execute("SELECT COUNT(*) FROM tournament_entries WHERE tournament_id=?", (tournament_id,)).fetchone()[0] < 2:
                raise RuntimeError('Turniej nie ma wystarczającej liczby zawodników')
            c.execute("UPDATE tournaments SET status='running' WHERE id=?", (tournament_id,))
        set_live('starting','Przygotowanie turnieju', tournament_id=tournament_id, execution_phase='model_test')
        def publish_runtime_status(stage, message, **fields):
            runtime_label = fields.get('model')
            if runtime_label:
                fields['model'] = _registry_display_name_for_runtime_model(
                    runtime_label, registry_names_by_filename)
            message = _registry_runtime_message(message, registry_names_by_filename)
            if runtime_context['white'] and runtime_context['black']:
                fields.setdefault('white', runtime_context['white'])
                fields.setdefault('black', runtime_context['black'])
            fields.setdefault('tournament_id', tournament_id)
            if runtime_context.get('pairing_id') is not None:
                fields.setdefault('pairing_id', runtime_context['pairing_id'])
            fields.setdefault('execution_phase', runtime_context['execution_phase'])
            set_live(stage, message, **fields)

        tournament_runtime = runtime_factory.create_runtime(on_status=publish_runtime_status)
        # This watcher belongs to this tournament only. It is joined before
        # the shared stop event can be cleared for the next tournament.
        cancel_runtime = tournament_runtime
        def cancel_on_stop():
            while not cancel_watcher_done.is_set():
                if tournament_stop_event.wait(0.1):
                    try:
                        cancel_runtime.request_cancel()
                    except Exception as exc:
                        cancel_errors.append(exc)
                    return
        cancel_watcher = threading.Thread(target=cancel_on_stop, name='arena-stop-watcher', daemon=True)
        cancel_watcher.start()

        tested_players = set()
        # Reuse completed answers for this competitor across tournaments. Once its
        # three knowledge answers are known, run at most one random health check per tournament.
        def ensure_player_test(player, pairing):
            player_id = player["model_id"]
            if tournament_stop_event.is_set():
                return False
            if player_id in tested_players:
                return True
            if not _passkey_test_applies(player, phone_inference_enabled):
                tested_players.add(player_id)
                return True
            with sqlite3.connect(DB) as db:
                known_rows = db.execute("SELECT DISTINCT question_fingerprint FROM passkey_test_answers WHERE model_id=? AND status='answered' AND question_no>0 AND question_fingerprint IS NOT NULL",
                                        (player_id,)).fetchall()
                random_done = db.execute("SELECT 1 FROM passkey_test_answers WHERE tournament_id=? AND model_id=? AND status='answered'",
                                          (tournament_id, player_id)).fetchone() is not None
            questions = passkey_test.questions_for_tournament([row[0] for row in known_rows], random_done)
            if not questions:
                tested_players.add(player_id)
                return True
            if tournament_stop_event.is_set():
                return False
            def publish_test(stage, message, **fields):
                fields.update(tournament_id=tournament_id, pairing_id=pairing['id'],
                              white=runtime_context['white'], black=runtime_context['black'],
                              execution_phase='model_test')
                fields.setdefault('model', player['name'])
                set_live(stage, message, **fields)
            publish_test('passkey_prepare',f'Przygotowanie testu Passkey: {player["name"]}', model=player['name'], execution_phase='model_test')
            assets = _prepare_single_model(player, on_status=publish_test)
            player.update(assets)
            try:
                for question_no, question in questions:
                    label=f'kontrola losowa' if question_no == 0 else f'pytanie {question_no}/3'
                    publish_test('passkey_question',f'Test Passkey: {label}', model=player['name'], question_no=question_no)
                    if tournament_stop_event.is_set():
                        break
                    answer = passkey_test.ask_passkey_question(tournament_runtime, player['path'], question, tournament_stop_event, draft_model_path=player.get('draft_path'), enable_thinking=player.get('thinking', False), temperature=player.get('inference', {}).get('temperature', 0.0), max_tokens=1800 if player.get('thinking') else 900, on_status=lambda: publish_test('passkey_generating', 'Oczekiwanie na odpowiedź testową modelu', model=player['name'], question_no=question_no, execution_phase='model_test'))
                    # A response that completed after stop was requested is not recorded;
                    # the unanswered question is reconstructed from durable answer rows.
                    if tournament_stop_event.is_set():
                        return False
                    if answer.get('status') != 'answered':
                        raise RuntimeError('Test kontrolny modelu nie został ukończony: ' + str(answer.get('status')))
                    with sqlite3.connect(DB) as db:
                        db.execute("INSERT OR REPLACE INTO passkey_test_answers (tournament_id,model_id,model_name,question_no,question,status,answer,elapsed_seconds,created_at,question_fingerprint) VALUES(?,?,?,?,?,?,?,?,?,?)",
                            (tournament_id, player_id, player['name'], question_no, question,
                             answer['status'], answer['answer'], answer['seconds'],
                             time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                             passkey_test.question_fingerprint(question)))
            finally:
                tournament_runtime.stop()
            if tournament_stop_event.is_set():
                return False
            tested_players.add(player_id)
            return True

        runtime_context['execution_phase'] = 'game'
        # Optional phone inference is explicitly opt-in. The Arena retains
        # one sequential runner and sole checkpoint ownership; no remote fallback.
        from remote_worker_runner_selection import select_game_runner
        phone_move_provider = None
        remote_worker_execution_view.current.begin_tournament(
            tournament_id, remote=phone_inference_enabled)
        if phone_inference_enabled:
            from remote_worker_phone_move_provider import ArenaPhonePoolProvider, PhoneMoveUnavailable
            phone_waker = _PhoneWaker(tournament_id)

            def report_phone_assignment(worker_id, job_id, fen, player):
                # Arena controls the FEN and worker association: this event
                # powers the Android read-only board, NOT local phone state.
                # The provider repeats this call while it waits: one job is
                # one journal event, repeats only refresh the live timestamp.
                phone_waker.assigned(job_id, player)
                if (not remote_worker_execution_view.current.note_assignment(
                        pairing['id'], worker_id, job_id) and refresh_live(job_id)):
                    return
                set_live(
                    'generating', 'Zadanie przydzielone telefonowi',
                    worker_id=worker_id, job_id=job_id, fen=fen,
                    model=player.get('name'), white=runtime_context.get('white'),
                    black=runtime_context.get('black'),
                    pairing_id=pairing['id'],
                )

            def report_phone_missing(player):
                # The game keeps its checkpoint and goes on when a phone is ready.
                if get_live().get('stage') != 'waiting_for_phones':
                    set_live('waiting_for_phones',
                             f"Brak gotowego telefonu dla {player.get('name')}. Zapisane ruchy zostają, "
                             'partia ruszy dalej, gdy telefon zgłosi gotowość.',
                             model=player.get('name'), pairing_id=pairing['id'])
                phone_waker.wake([player])

            phone_move_provider = ArenaPhonePoolProvider(
                DB, on_assignment=report_phone_assignment,
                wait_seconds=tournament_auto_resume.WAIT_SECONDS, on_waiting=report_phone_missing,
            )
        game_runner = select_game_runner(
            'local',
            local_factory=lambda: engine_runner.SequentialChessRunner(
                tournament_runtime, move_provider=phone_move_provider,
            ),
        )
        phone_lost = False
        while True:
            if tournament_stop_event.is_set():
                break
            set_live('pairing_select', 'Wybór następnej pary', tournament_id=tournament_id, execution_phase='pairing_selection', pairing_id=None, model=None, question_no=None)
            pairing, checkpoint = _select_tournament_pairing(tournament_id, draft_enabled)
            if pairing is None:
                break
            white, black = _resolve_pairing_players(players, pairing)
            runtime_context['white'] = white['name']
            runtime_context['black'] = black['name']
            # Test only entrants needed by the selected pairing. An existing
            # checkpoint remains authoritative until the pair is ready.
            runtime_context['execution_phase'] = 'model_test'
            runtime_context['pairing_id'] = pairing['id']
            if not ensure_player_test(white, pairing) or not ensure_player_test(black, pairing):
                break
            if tournament_stop_event.is_set():
                break
            runtime_context['execution_phase'] = 'game'
            variant = checkpoint.get('variant', 'standard') if checkpoint else 'elimination'
            if phone_move_provider is not None:
                if not _wait_for_phone_pair(phone_move_provider.delivery, white, black, variant,
                                            on_wait=lambda: phone_waker.wake([white, black])):
                    break
            if checkpoint:
                _validate_tournament_checkpoint(tournament_id, checkpoint, pairing, white, black)
                resume_moves = checkpoint.get('moves') or []
                resume_times = checkpoint.get('move_times') or []
                resume_fen = checkpoint.get('fen')
                game_started = checkpoint.get('game_started') or time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
            else:
                resume_moves, resume_times, resume_fen = [], [], EliminationBoard().fen()
                game_started = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
                tournament_checkpoint.save(DB, tournament_id, _tournament_checkpoint_payload(
                    tournament_id, pairing, white, black, game_started, [], [], resume_fen, variant=variant))
            with league.connect() as c:
                c.execute("UPDATE tournament_pairings SET status='running' WHERE id=? AND status='pending'", (pairing['id'],))
                active = c.execute(
                    "SELECT status FROM tournament_pairings WHERE id=? AND tournament_id=?",
                    (pairing['id'], tournament_id)).fetchone()
                if active is None or active['status'] != 'running':
                    raise RuntimeError('Nie udało się zarezerwować parowania do wznowienia')
            # Always refresh after pending→running, including resumed checkpoints.
            # This closes the crash window before model preparation / first move.
            tournament_checkpoint.save(DB, tournament_id, _tournament_checkpoint_payload(
                tournament_id, pairing, white, black, game_started,
                resume_moves, resume_times, resume_fen, variant=variant))
            set_live('game_resume_prepare' if checkpoint else 'game_prepare',f'Przygotowanie partii: {white["name"]} vs {black["name"]}', white=white['name'], black=black['name'], pairing_id=pairing['id'], execution_phase='game', variant=variant, moves=resume_moves, fen=resume_fen, last_move=(resume_moves[-1] if resume_moves else None), response=None, proposed_move=None, legal_moves=[])
            white_assets, black_assets = _prepare_game_execution_assets(
                white, black, phone_inference_enabled=phone_inference_enabled, on_status=set_live,
            )
            set_live('game_ready',f'Partia gotowa: {white["name"]} vs {black["name"]}', white=white['name'], black=black['name'], pairing_id=pairing['id'])
            game_white = {**white, **white_assets}; game_black = {**black, **black_assets}
            set_live('game_resumed' if checkpoint else 'game_running','Wznowiono partię' if checkpoint else 'Rozpoczęto partię', white=white['name'], black=black['name'], pairing_id=pairing['id'], moves=resume_moves, fen=resume_fen, last_move=(resume_moves[-1] if resume_moves else None))
            checkpoint_moves = [dict(item) for item in resume_moves]
            checkpoint_times = [float(value) for value in resume_times]
            def publish_move(move):
                checkpoint_moves.append(dict(move))
                checkpoint_times.append(float(move.get('seconds') or 0))
                saved_fen = move.get('fen')
                next_checkpoint = _tournament_checkpoint_payload(
                    tournament_id, pairing, white, black, game_started,
                    checkpoint_moves, checkpoint_times, saved_fen, variant=variant)
                if phone_move_provider is None:
                    tournament_checkpoint.save(DB, tournament_id, next_checkpoint)
                else:
                    # Same SQLite IMMEDIATE transaction commits the ONLY Arena
                    # checkpoint and releases the phone result/lease. A crash
                    # can never leave an idle phone with an uncommitted move.
                    phone_move_provider.commit_checkpoint_for_record(
                        tournament_id, next_checkpoint, move)
                set_live('move_played', f"Ruch {move['ply']}: {move['san']} ({move['uci']})",
                         model=move['model'], color=move['color'], white=white['name'], black=black['name'], pairing_id=pairing['id'],
                         fen=move.get('fen'), last_move=move, moves=live_moves_snapshot(move))
                observations = move.get('budget_observations') or []
                player = players.get(move.get('model_id'))
                if player and observations:
                    try:
                        league.record_token_budget_observations(
                            tournament_id, move['model_id'], player['model_sha256'],
                            player['draft_sha256'], player['base_inference'], observations)
                    except Exception as budget_error:
                        set_live('token_budget_record_error',
                                 'Nie zapisano obserwacji limitu tokenów: ' + str(budget_error),
                                 model=move.get('model'))
            try:
                try:
                    result = game_runner.play_game(
                        game_white, game_black, tournament_stop_event,
                        progress=publish_move, resume_moves=resume_moves,
                        resume_fen=resume_fen, resume_move_times=resume_times, variant=variant)
                except engine_runner.RunnerError as exc:
                    if tournament_stop_event.is_set() or 'Turniej zatrzymany przez operatora' in str(exc):
                        result = {'status': 'stopped', 'fen': exc.fen,
                                  'moves': exc.move_records, 'move_times': exc.move_times}
                    elif phone_move_provider is not None and isinstance(exc.__cause__, PhoneMoveUnavailable):
                        # #1040: a missing phone is not a chess result. Keep the moves.
                        phone_lost = True
                        tournament_error = str(exc)
                        result = {'status': 'stopped'}
                    else:
                        failed_player = players.get(exc.model_id)
                        if failed_player and exc.budget_observations:
                            league.record_token_budget_observations(
                                tournament_id, exc.model_id, failed_player['model_sha256'],
                                failed_player['draft_sha256'], failed_player['base_inference'],
                                exc.budget_observations)
                        try:
                            decision = adjudication.adjudicate_failure(
                                exc.fen, exc.move_records, exc.color, exc.uci_attempts, variant=variant)
                        except Exception as analysis_error:
                            decision = {'status': 'unresolved', 'reason': 'adjudication_exception',
                                        'error': f'{type(analysis_error).__name__}: {analysis_error}'[:500]}
                        failure = _persist_failed_game(
                            tournament_id, pairing, white, black, game_started, exc, decision)
                        if not failure['adjudicated']:
                            set_live('game_failed', 'Partia nierozstrzygnięta po awarii',
                                     white=white['name'], black=black['name'], pairing_id=pairing['id'],
                                     game_id=failure['game_id'], result='failed',
                                     adjudication_status='unresolved',
                                     adjudication_reason=decision.get('reason'),
                                     failure_reason=str(exc)[:500])
                            raise
                        result = {'status': 'adjudicated', **failure}
            finally:
                tournament_runtime.stop()
            if result['status'] == 'stopped':
                # The initial checkpoint and every verified move were durably saved
                # before inference/runtime shutdown. Keep that exact checkpoint intact.
                break
            if result.get('adjudicated'):
                game_id = result['game_id']
            else:
                game_ended = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
                with sqlite3.connect(DB, timeout=10) as db:
                    db.execute('BEGIN IMMEDIATE')
                    existing = db.execute('SELECT id FROM games WHERE tournament_id=? AND pairing_id=?',
                                          (tournament_id, pairing['id'])).fetchone()
                    if existing:
                        game_id = existing[0]
                    else:
                        cur = db.execute("INSERT INTO games(started_at,ended_at,white_model,black_model,result,pgn,move_count,illegal_attempts,avg_move_seconds,tournament_id,pairing_id,move_times_json,inference_metadata_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (game_started, game_ended, white['name'], black['name'], result['result'], result['pgn'],
                             len(result['moves']), 0, result['avg_move_seconds'], tournament_id, pairing['id'],
                             json.dumps(result['move_times']), json.dumps(result['moves'], ensure_ascii=False)))
                        game_id = cur.lastrowid
                    winner_id = None
                    if pairing.get('stage') == 'draft':
                        if result['result'] == '1-0':
                            winner_id = white['model_id']
                        elif result['result'] == '0-1':
                            winner_id = black['model_id']
                        else:
                            seeds = db.execute('SELECT model_id,seed FROM tournament_seeds WHERE tournament_id=? AND model_id IN (?,?)',
                                               (tournament_id, white['model_id'], black['model_id'])).fetchall()
                            seed_by_model = {row[0]: row[1] for row in seeds}
                            if len(seed_by_model) != 2:
                                raise RuntimeError('Brak rozstawień potrzebnych do rozstrzygnięcia remisu w drabince')
                            winner_id = white['model_id'] if seed_by_model[white['model_id']] < seed_by_model[black['model_id']] else black['model_id']
                    db.execute("UPDATE tournament_pairings SET status='completed',game_id=?,winner_model_id=? WHERE id=?",
                               (game_id, winner_id, pairing['id']))
                    db.execute('DELETE FROM tournament_checkpoints WHERE tournament_id=?', (tournament_id,))
                    db.commit()
            if pairing.get('stage') == 'draft':
                champion = league.draft_champion(tournament_id)
                if champion:
                    set_live('draft_champion', f'Zwycięzca draftu: {players[champion]["name"]}', tournament_id=tournament_id, champion=players[champion]['name'])
            set_live('game_adjudicated' if result.get('adjudicated') else 'game_finished',
                     ('Partia rozstrzygnięta analizą lokalnego silnika: ' if result.get('adjudicated') else 'Partia zakończona: ')+result['result'],
                     white=white['name'], black=black['name'], result=result['result'],
                     game_id=game_id, move_count=len(result['moves']), fen=result['fen'],
                     moves=result['moves'], generation_started_at=None,
                     pairing_stage=pairing.get('stage','league'),
                     adjudication_status='adjudicated' if result.get('adjudicated') else 'not_applicable',
                     adjudication_reason=(result.get('adjudication') or {}).get('reason'))
            # Keep cached weights only while some pending/resumable game still needs them.
            # This also frees models eliminated from the draft bracket immediately.
            try:
                cleanup_unneeded_models(league.tournament_required_version_ids(tournament_id))
            except Exception as cleanup_exc:
                set_live('model_cleanup_deferred', 'Usuwanie niepotrzebnych modeli odroczone: '+str(cleanup_exc),
                         tournament_id=tournament_id, pairing_id=pairing['id'])
        # Always close the owned runtime before publishing any terminal state.
        # STOP can arrive during finalization, not just during inference.
        cancel_watcher_done.set()
        if cancel_watcher is not None:
            cancel_watcher.join()
        tournament_runtime.shutdown()
        tournament_runtime = None
        if cancel_errors:
            raise RuntimeError('Nie potwierdzono zatrzymania silnika: ' + str(cancel_errors[0]))
        with league.connect() as c:
            unfinished = c.execute("SELECT COUNT(*) FROM tournament_pairings WHERE tournament_id=? AND status IN ('pending','running')", (tournament_id,)).fetchone()[0]
            status = 'completed' if unfinished == 0 else ('stopped' if phone_lost or tournament_stop_event.is_set() else 'failed')
            c.execute('UPDATE tournaments SET status=? WHERE id=?', (status, tournament_id))
        set_live('completed' if status == 'completed' else status, 'Turniej zakończony' if status == 'completed' else (PHONE_LOST_MESSAGE if status == 'stopped' and phone_lost else 'Turniej wstrzymany; możliwe wznowienie' if status == 'stopped' else 'Turniej zakończony błędem'), tournament_id=tournament_id)
        if status == 'completed':
            try:
                admission_result = league.finalize_late_admission_batch(tournament_id)
                if admission_result:
                    set_live('completed',
                             f"Eliminacje zakończone: dopuszczono {admission_result['qualified_count']} nowych zawodników",
                             tournament_id=tournament_id, admission=admission_result)
            except Exception as admission_exc:
                tournament_error = (tournament_error + '; ' if tournament_error else '') + 'Admission finalization failed: ' + str(admission_exc)
                set_live('admission_finalize_error', 'Nie udało się zatwierdzić wyników eliminacji: ' + str(admission_exc),
                         tournament_id=tournament_id)
    except Exception as exc:
        tournament_error = str(exc)
        if isinstance(exc, TournamentPreflightError):
            set_live('blocked','Start turnieju zablokowany przez preflight: '+str(exc),
                     error=str(exc), tournament_id=tournament_id)
        else:
            diagnostics = {}
            if isinstance(exc, engine_runner.RunnerError):
                diagnostics = {
                    'model': exc.model_name,
                    'color': exc.color,
                    'fen': exc.fen,
                    'legal_moves': exc.legal_moves,
                    'uci_attempts': exc.uci_attempts,
                }
            set_live('error','Błąd turnieju: '+str(exc), error=str(exc), **diagnostics)
            with league.connect() as c:
                c.execute("UPDATE tournaments SET status='failed' WHERE id=?", (tournament_id,))
    finally:
        try:
            cancel_watcher_done.set()
            if cancel_watcher is not None:
                cancel_watcher.join()
            if tournament_runtime:
                try:
                    tournament_runtime.shutdown()
                except Exception as cleanup_exc:
                    tournament_error = (tournament_error + '; ' if tournament_error else '') + 'Runner shutdown failed: ' + str(cleanup_exc)
            tournament_runtime = None
            if preflight_passed:
                try:
                    cleanup_unneeded_models()
                except Exception as cleanup_exc:
                    tournament_error = (tournament_error + '; ' if tournament_error else '') + 'Model cleanup deferred: ' + str(cleanup_exc)
        finally:
            model_store.MODEL_LIFECYCLE_LOCK.release()


def start_tournament(tournament_id):
    global tournament_thread, tournament_error
    with lock:
        if tournament_thread and tournament_thread.is_alive():
            raise RuntimeError('Inny turniej jest już uruchomiony')
        with league.connect() as c:
            row = c.execute('SELECT status,resume_blocked,parent_tournament_id FROM tournaments WHERE id=?', (tournament_id,)).fetchone()
            if not row:
                raise ValueError('Nie znaleziono turnieju')
            if row['resume_blocked']:
                raise RuntimeError('Wznowienie zablokowane: poprzedni proces nie pozostawił poprawnego checkpointu. Wymagany jest ręczny przegląd stanu.')
            if row['parent_tournament_id'] is not None:
                parent = c.execute('SELECT status FROM tournaments WHERE id=?', (row['parent_tournament_id'],)).fetchone()
                if parent is None or parent['status'] != 'stopped':
                    raise RuntimeError('Eliminacje można uruchomić tylko wtedy, gdy turniej nadrzędny jest bezpiecznie zatrzymany')
            if row['status'] not in ('planned', 'stopped', 'failed'):
                raise RuntimeError(f'Nie można uruchomić turnieju ze statusem: {row["status"]}')
            entries_count = c.execute('SELECT COUNT(*) FROM tournament_entries WHERE tournament_id=?', (tournament_id,)).fetchone()[0]
            pairings = c.execute("SELECT COUNT(*) FROM tournament_pairings WHERE tournament_id=? AND status IN ('pending','running')", (tournament_id,)).fetchone()[0]
        if entries_count < 2 or pairings < 1:
            raise RuntimeError('Turniej nie ma co najmniej dwóch uczestników i oczekujących par')
        with league.connect() as c:
            orphan_running = c.execute("SELECT COUNT(*) FROM tournament_pairings p WHERE p.tournament_id=? AND p.status='running'", (tournament_id,)).fetchone()[0]
        checkpoint = tournament_checkpoint.load(DB, tournament_id)
        if orphan_running and checkpoint is None:
            raise RuntimeError('Wykryto rozpoczętą partię bez checkpointu. Wznowienie zablokowane, aby nie utracić ani nie zdublować stanu.')
        # Serialize preflight against manual cleanup. The worker repeats it after
        # acquiring the same lifecycle lock to close the start/cleanup race.
        with model_store.MODEL_LIFECYCLE_LOCK:
            preflight = tournament_preflight(tournament_id)
        if not preflight['ready']:
            if preflight.get('only_phones_missing') and worker_model_sync.enabled():
                blocked = {entry['model_id'] for entry in preflight['blocked']}
                _prepare_phone_models([entry.get('sha256') for entry in preflight['entrants']
                                       if entry['model_id'] in blocked][:2])
            failure = (TournamentPhonesNotReadyError if preflight.get('only_phones_missing')
                       else TournamentPreflightError)
            raise failure(_preflight_error_message(preflight))
        # Freeze the original roster only after all start checks passed. The
        # snapshot is immutable across stops, resumes, and process restarts.
        if row['parent_tournament_id'] is None:
            league.initialize_late_admission_quota(tournament_id)
        tournament_auto_resume.manual_start(DB, tournament_id)
        tournament_stop_event.clear()
        tournament_error = ''
        tournament_thread = threading.Thread(target=tournament_loop, args=(tournament_id,), daemon=True)
        tournament_thread.start()
        return {'id': tournament_id, 'status': 'starting',
                'entrants': len(preflight['entrants']),
                'runtime_available': preflight['runtime_available']}


def state():
    outcome = board.outcome(claim_draw=True)
    try:
        mem = {}
        for line in Path('/proc/meminfo').read_text().splitlines():
            if line.startswith(('MemAvailable:', 'MemTotal:')):
                k, v = line.split(':', 1); mem[k] = int(v.strip().split()[0]) // 1024
    except Exception:
        mem = {}
    return {
        'fen': board.fen(), 'moves': moves[:], 'turn': 'white' if board.turn else 'black',
        'game_over': bool(outcome), 'result': outcome.result() if outcome else None,
        'termination': outcome.termination.name if outcome else None,
        'models': models(), 'active_model': active_model(), 'llm_online': llm_health(), 'running': running,
        'illegal_attempts': illegal_moves,
        'avg_move_seconds': round(sum(timings)/len(timings), 3) if timings else None,
        'last_move': last_move, 'error': last_error, 'memory_mb': mem,
        'games_saved': sqlite3.connect(DB).execute('SELECT COUNT(*) FROM games').fetchone()[0],
        'tournament_error': tournament_error,
        'tournament_running': bool(tournament_thread and tournament_thread.is_alive()),
        'live': get_live()
    }


def do_step():
    global illegal_moves, last_error, last_move
    with lock:
        if board.is_game_over(claim_draw=True):
            finish_game(); return
        model = active_model()
        if not model:
            last_error = 'Brak pliku GGUF w katalogu modeli.'
            raise RuntimeError(last_error)
        if not llm_health():
            last_error = 'Lokalny serwer modelu nie odpowiada na 127.0.0.1:8088.'
            raise RuntimeError(last_error)
        t0 = time.monotonic()
        try:
            move = ask_model(model, board)
        except Exception as e:
            illegal_moves += 1
            last_error = str(e)
            raise
        elapsed = time.monotonic() - t0
        san = board.san(move)
        board.push(move)
        moves.append({'uci': move.uci(), 'san': san, 'by': 'white' if not board.turn else 'black', 'seconds': round(elapsed, 3)})
        timings.append(elapsed)
        last_move = move.uci()
        last_error = ''
        if board.is_game_over(claim_draw=True):
            finish_game()


def autoplay_loop():
    global running, last_error
    while True:
        with lock:
            active = running
        if not active:
            break
        try:
            do_step()
        except Exception:
            with lock:
                running = False
            break
        time.sleep(0.15)


def search_hf_models(query):
    import urllib.parse, urllib.request
    query = (query or '').strip()[:100]
    if len(query) < 2:
        raise ValueError('Wpisz co najmniej 2 znaki')
    params = urllib.parse.urlencode([('search',query),('filter','gguf'),('sort','downloads'),('direction','-1'),('limit','12'),('expand[]','siblings'),('expand[]','cardData')])
    headers={'User-Agent':'LocalAIChessArena/0.1','Accept':'application/json'}
    req=urllib.request.Request('https://huggingface.co/api/models?'+params,headers=headers)
    with urllib.request.urlopen(req,timeout=12) as response:
        data=json.loads(response.read(2_000_000))
    results=[]
    for item in data:
        repo=item.get('id') or ''
        if not repo: continue
        card=item.get('cardData') or {}
        tags=item.get('tags') or []
        license_name=card.get('license') or next((t.split(':',1)[1] for t in tags if t.startswith('license:')),'')
        tree_url='https://huggingface.co/api/models/'+urllib.parse.quote(repo,safe='/')+'/tree/main?recursive=true&expand=true'
        try:
            with urllib.request.urlopen(urllib.request.Request(tree_url,headers=headers),timeout=10) as response:
                tree=json.loads(response.read(4_000_000))
        except Exception:
            tree=[]
        files=[]; draft_files=[]
        for f in tree:
            name=f.get('path') or ''
            base=name.rsplit('/',1)[-1].lower()
            if f.get('type')!='file' or not name.lower().endswith('.gguf'): continue
            lfs=f.get('lfs') or {}
            asset={'filename':name,'size_bytes':lfs.get('size') or f.get('size'),'sha256':lfs.get('oid') if len(lfs.get('oid') or '')==64 else None}
            if __import__('re').search(r'(?:^|[-_])draft[-_].*\.gguf$', base):
                draft_files.append(asset); continue
            if any(part.lower().startswith(('mmproj','imatrix','mtp-','patch-','adapter','projector')) for part in name.split('/')) or __import__('re').search(r'\d{5}-of-\d{5}\.gguf$',base): continue
            files.append(asset)
        for asset in files:
            base=asset['filename'].rsplit('/',1)[-1]
            lower=base.lower()
            expected=lower.replace('nomtp-','draft-',1) if 'nomtp-' in lower else ''
            companions=[d for d in draft_files if d['filename'].rsplit('/',1)[-1].lower()==expected]
            if companions:
                asset['draft_models']=sorted(companions,key=lambda d:d['filename'].lower())
        files.sort(key=lambda f:(f['size_bytes'] is None,f['size_bytes'] or 10**30,f['filename']))
        if files:
            results.append({'repo_id':repo,'name':repo,'downloads':item.get('downloads',0),'likes':item.get('likes',0),'license':license_name or 'nieustalona','source':'https://huggingface.co/'+repo,'files':files[:8]})
    return results


def fetch_hf_license_evidence(source):
    """Fetch pinned HF metadata plus bounded README/LICENSE excerpts; never approve."""
    import urllib.parse
    from urllib.error import HTTPError, URLError
    parsed = urllib.parse.urlparse((source or '').strip())
    if parsed.scheme != 'https' or parsed.hostname != 'huggingface.co' or parsed.port or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError('Automatyczne pobieranie dowodów obsługuje wyłącznie repozytoria huggingface.co przez HTTPS')
    parts = [part for part in parsed.path.split('/') if part]
    if len(parts) != 2 or any(part in ('.', '..') for part in parts):
        raise ValueError('Źródło musi wskazywać dokładnie repozytorium autora/modelu na Hugging Face')
    repo = '/'.join(parts)
    headers = {'User-Agent': 'LocalAIChessArena/0.1', 'Accept': 'application/json'}
    api_url = 'https://huggingface.co/api/models/' + urllib.parse.quote(repo, safe='/') + '?expand%5B%5D=siblings'
    req = urllib.request.Request(api_url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=12) as response:
            if urllib.parse.urlparse(response.geturl()).hostname != 'huggingface.co':
                raise ValueError('Nieoczekiwane przekierowanie podczas pobierania metadanych')
            card = json.loads(response.read(1_000_000))
    except (HTTPError, URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise ValueError(f'Nie udało się pobrać metadanych repozytorium Hugging Face: {exc}') from exc
    card_data = card.get('cardData') or {}
    tags = card.get('tags') or []
    license_name = card_data.get('license') or next((t.split(':', 1)[1] for t in tags if isinstance(t, str) and t.startswith('license:')), '')
    license_url = card_data.get('license_link') or ''
    siblings = card.get('siblings') or []
    filenames = sorted({item.get('rfilename') for item in siblings if isinstance(item, dict) and isinstance(item.get('rfilename'), str)})
    license_files = [name for name in filenames if name.split('/')[-1].lower() in ('license', 'license.md', 'license.txt', 'copying', 'copying.md', 'notice', 'notice.md')]
    readme_file = next((name for name in filenames if name.lower() == 'readme.md'), None)
    revision = card.get('sha') if isinstance(card.get('sha'), str) and re.fullmatch(r'[0-9a-fA-F]{40}', card.get('sha')) else 'main'

    def fetch_document(filename, limit):
        quoted_path = '/'.join(urllib.parse.quote(part, safe='') for part in filename.split('/'))
        raw_url = 'https://huggingface.co/' + repo + '/raw/' + revision + '/' + quoted_path
        request = urllib.request.Request(raw_url, headers={'User-Agent': 'LocalAIChessArena/0.1', 'Accept': 'text/plain'})
        try:
            with urllib.request.urlopen(request, timeout=12) as response:
                if urllib.parse.urlparse(response.geturl()).hostname != 'huggingface.co':
                    raise ValueError('Nieoczekiwane przekierowanie dokumentu poza huggingface.co')
                payload = response.read(limit + 1)
            truncated = len(payload) > limit
            payload = payload[:limit]
            decoded = payload.decode('utf-8', errors='replace')
            return {
                'path': filename, 'url': raw_url, 'sha256': hashlib.sha256(payload).hexdigest(),
                'bytes': len(payload), 'truncated': truncated, 'excerpt': decoded
            }
        except (HTTPError, URLError, TimeoutError, OSError, ValueError) as exc:
            return {'path': filename, 'url': raw_url, 'fetch_error': str(exc)[:300]}

    documents = []
    if readme_file:
        documents.append(fetch_document(readme_file, 32768))
    for filename in license_files[:3]:
        documents.append(fetch_document(filename, 65536))
    successful_docs = [doc for doc in documents if 'excerpt' in doc]
    evidence = {
        'provider': 'Hugging Face', 'repo_id': repo, 'repo_url': 'https://huggingface.co/' + repo,
        'api_url': api_url, 'revision': revision,
        'readme_url': 'https://huggingface.co/' + repo + '/blob/' + revision + '/README.md',
        'license': license_name or None, 'license_link': license_url or None,
        'license_files': ['https://huggingface.co/' + repo + '/blob/' + revision + '/' + '/'.join(urllib.parse.quote(part, safe='') for part in filename.split('/')) for filename in license_files],
        'license_name': card_data.get('license_name'), 'base_model': card_data.get('base_model'),
        'tags': [t for t in tags if isinstance(t, str) and t.startswith('license:')],
        'documents': documents,
        'fetched_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
        'evidence_status': 'metadata_and_documents_found' if license_name and successful_docs else ('documents_found_metadata_missing' if successful_docs else ('metadata_found' if license_name else 'license_not_declared')),
        'approval_note': 'Treść dokumentów jest dowodem źródłowym, nie opinią prawną ani automatyczną zgodą. Weryfikacja wymaga ludzkiego przeglądu warunków.'
    }
    return evidence

def _panel_run_local_game():
    """Called with the existing game lock held."""
    global running
    running = True
    threading.Thread(target=autoplay_loop, daemon=True).start()


def _panel_stop_local_game():
    """Called with the existing game lock held."""
    global running
    running = False


def _panel_reset_local_game():
    """Called with the existing game lock held."""
    global board, moves, timings, illegal_moves, running, started_at, last_error, last_move
    running = False; board = EliminationBoard(); moves = []; timings = []; illegal_moves = 0
    started_at = time.time(); last_error = ''; last_move = None


# RBAC V2 stays dormant: only an explicit, separately approved composition step may set this.
ARENA_AUTH_V2 = None


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass
    def send_json(self, obj, code=200, extra_headers=()):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header('Content-Type','application/json; charset=utf-8')
        self.send_header('Content-Length',str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        for name, value in extra_headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)
    def send_html_file(self, filename, code=200):
        return send_html_file(self, ROOT, filename, code)
    def send_panel_asset(self, url_path):
        return send_panel_asset(self, ROOT, url_path)
    def authenticated_user(self):
        return arena_auth.session_user(self.headers.get('Cookie'))
    def _v2_authority(self):
        # RBAC V2 is inactive: nothing in this process injects an authority.
        return ARENA_AUTH_V2
    def do_GET(self):
        raw_path = self.path
        path = _route_path(raw_path)
        if path == android_release_feed.ROUTE:
            if raw_path != path:
                self.send_json({"error": "Unsupported release feed query"}, 400)
                return
            if os.environ.get("ARENA_ANDROID_RELEASE_FEED_ENABLED") != "1":
                self.send_json(android_release_feed.unknown_snapshot(), 503)
                return
            snapshot = _android_release_feed.read()
            self.send_json(snapshot, 200 if snapshot["state"] == "verified" else 503)
            return
        if send_public_icon(self, ROOT, path):
            return
        if worker_release_page.send(self, path):
            return
        if public_game_view.send(self, ROOT, path, DB):
            return
        dispatch_panel_get(
            self, path, raw_path, DB=DB, lock=lock, state=state, get_live=get_live,
            search_hf_models=search_hf_models, _read_tournament_events=_read_tournament_events,
            _event_journal=_event_journal, tournament_preflight=tournament_preflight,
            authority=self._v2_authority(),
        )
    def _read_worker_request(self, path):
        if not _worker_rate_policy.admit_peer(path.rsplit('/', 1)[-1], self.client_address[0]):
            raise WorkerRequestError(429)
        return read_worker_json(self, path)

    def _admit_worker_identity(self, path, worker_id):
        if not _worker_rate_policy.admit_authenticated(path.rsplit('/', 1)[-1], worker_id):
            raise WorkerRequestError(429)

    def _reject_worker_request(self, exc):
        self.close_connection = True
        self.send_json({'error': 'Limit żądań' if exc.status == 429 else 'Nieprawidłowe żądanie Workera'}, exc.status)

    def do_POST(self):
        path = _route_path(self.path)
        if dispatch_worker_post(self, path, DB, live_lock, live_status):
            return
        dispatch_panel_post(
            self, path, DB=DB, lock=lock, state=state, do_step=do_step,
            run_local_game=_panel_run_local_game, stop_local_game=_panel_stop_local_game,
            reset_local_game=_panel_reset_local_game,
            get_tournament_thread=lambda: tournament_thread,
            get_tournament_stop_event=lambda: tournament_stop_event,
            start_tournament=start_tournament, _read_tournament_events=_read_tournament_events,
            LIVE_EVENT_RETENTION_SECONDS=LIVE_EVENT_RETENTION_SECONDS,
            fetch_hf_license_evidence=fetch_hf_license_evidence,
            authority=self._v2_authority(),
        )

def _maybe_enable_rbac_v2(db_path, coordinator_lock):
    """Opt-in RBAC V2 (ARENA_AUTH_V2_ENABLED=1); otherwise None and V1 is unchanged.

    V2 tables must already be installed offline. Any failure aborts startup
    instead of silently falling back; unsetting the variable restores V1.
    """
    if os.environ.get('ARENA_AUTH_V2_ENABLED') != '1':
        return None
    authority = arena_auth.ArenaAuthV2(db_path, coordinator_lock, origin=os.environ.get('ARENA_AUTH_ORIGIN', ''))
    authority.start_epoch()
    print('RBAC V2 enabled', flush=True)
    return authority


if __name__ == '__main__':
    from remote_worker_coordinator_lock import CoordinatorLock
    DB.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Hold exclusive ownership before any database recovery or writes.
    _coordinator_lock = CoordinatorLock(DB).acquire()
    db_init()
    ARENA_AUTH_V2 = _maybe_enable_rbac_v2(DB, _coordinator_lock)
    remote_worker_job_registry.WorkerJobRegistry(DB).recover_after_restart()
    deployment = resolve_runtime_deployment()
    lease_broker = None
    lease_broker_thread = None
    runtime_api_worker = None
    shutdown_requested = threading.Event()
    previous_sigterm = signal.signal(signal.SIGTERM, lambda *_: shutdown_requested.set())
    previous_sigint = signal.signal(signal.SIGINT, lambda *_: shutdown_requested.set())
    try:
        if deployment.supervisor_requested:
            # The API process owns SQLite schema and writes. The root supervisor
            # can reach only this fixed, peer-credential-gated lease protocol.
            lease_store = SQLiteRuntimeUnitStore(DB, initialize_schema=True, unit_namespace=deployment.unit_namespace)
            lease_broker = RuntimeLeaseBrokerServer(
                deployment.lease_broker_socket, store=lease_store,
                allowed_uid=0, socket_mode=0o660, unit_namespace=deployment.unit_namespace,
            )
            lease_broker_thread = threading.Thread(
                target=lease_broker.serve_forever,
                daemon=True,
                name='runtime-lease-broker',
            )
            lease_broker_thread.start()
            if not lease_broker.ready.wait(timeout=5):
                raise RuntimeError('Runtime lease broker did not become ready.')
        recovery = recover_runtime_on_startup(
            deployment=deployment,
            # The privileged supervisor owns exact-unit recovery and handoff
            # cleanup. It calls back into the already-ready API lease broker.
            supervisor_recover=(
                lambda: supervisor_request(
                    deployment.supervisor_socket, "recover", None,
                    timeout_seconds=1800.0,
                )
            ),
            executor_recover=runtime_executor.recover_orphaned_jobs,
        )
        executor_recovery = recovery['executor']
        if executor_recovery['count']:
            print(f"Recovered {executor_recovery['count']} orphaned runtime test job(s)", flush=True)
        # Production-only dispatcher: the profile resolver has already checked
        # the explicit acknowledgement, systemd backend, canonical paths and
        # independent execution opt-in. Startup recovery must finish first.
        runtime_runner = RuntimeSupervisorClientRunner(
            supervisor_socket=deployment.supervisor_socket,
        )
        def cancel_runtime_job_for_shutdown(job_id):
            # Persist cancellation while the API-owned broker and DB are still
            # available. The executor's live cancellation predicate observes
            # this flag and the supervisor revalidates it before unit start.
            with league.connect() as connection:
                runtime_executor._init(connection)
                connection.execute(
                    "UPDATE runtime_test_jobs SET cancel_requested=1 "
                    "WHERE id=? AND status IN ('queued','running')",
                    (job_id,),
                )

        if deployment.production_requested:
            runtime_api_worker = RuntimeApiWorker(
                deployment=deployment, runner=runtime_runner,
                cancel_active=cancel_runtime_job_for_shutdown,
            )
        if not shutdown_requested.is_set():
            if runtime_api_worker is not None:
                runtime_api_worker.start()
            if background_jobs_enabled():
                threading.Thread(
                    target=_worker_telemetry_cleanup_loop, args=(shutdown_requested,),
                    daemon=True, name='worker-telemetry-cleanup',
                ).start()
                threading.Thread(target=_hf_download_planner_loop, daemon=True, name='hf-download-planner').start()
                hf_candidate_queue.start_background_workers()
                hf_candidate_runtime.start_background_planner()
            threading.Thread(
                target=tournament_start_requests.serve,
                args=(DB, shutdown_requested, start_tournament,
                      tournament_auto_resume.TournamentAutoResume(DB, live=set_live)),
                daemon=True, name='tournament-start-requests',
            ).start()
            LOG_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
            _prune_jsonl(LIVE_EVENTS_LOG, LIVE_EVENT_RETENTION_SECONDS, 500)
            _prune_jsonl(MODEL_RESPONSES_LOG, MODEL_RESPONSE_RETENTION_SECONDS, 200)
            http_server = ThreadingHTTPServer((HOST, PORT), Handler)
            bound_host, bound_port = http_server.server_address[:2]
            print(f'Local AI Chess Arena: http://{bound_host}:{bound_port}', flush=True)
            _serve_http_until_shutdown(http_server, shutdown_requested)
            if shutdown_requested.is_set():
                remote_worker_job_registry.WorkerJobRegistry(DB).mark_clean_shutdown()
    finally:
        try:
            if runtime_api_worker is not None:
                # The longest supervisor start request is bounded at 1800s;
                # exact-unit stop may need up to 120s after cancellation.
                runtime_api_worker.stop(timeout_seconds=1930)
        finally:
            try:
                if lease_broker is not None:
                    lease_broker.shutdown()
            finally:
                try:
                    if lease_broker_thread is not None:
                        lease_broker_thread.join(timeout=5)
                finally:
                    signal.signal(signal.SIGTERM, previous_sigterm)
                    signal.signal(signal.SIGINT, previous_sigint)
