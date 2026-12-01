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
import tournament_checkpoint
import tournament_notifications

import tournament_statistics
import tournament_eta
import remote_worker_tokens
import worker_telemetry
import worker_telemetry_http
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
import remote_worker_job_delivery
from remote_worker_http_validation import read_worker_json, WorkerRequestError
from remote_worker_rate_policy import WorkerRatePolicy
import remote_worker_jobs
import remote_worker_version_reports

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
        if stage in ('game_prepare', 'game_resume_prepare', 'game_ready'):
            fields['game_state'] = 'preparing'
        elif stage in ('game_running', 'game_resumed'):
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


def _require_phone_pair_ready(delivery, white, black, variant):
    """Recheck the selected pair before reserving a new checkpoint."""
    if variant not in ('standard', 'elimination'):
        raise ValueError('Nieznany wariant partii')
    protocol = 3 if variant == 'elimination' else 2
    for player in (white, black):
        if delivery.find_ready_worker(player.get('model_sha256'), protocol) is None:
            raise RuntimeError(f"Brak gotowego telefonu dla {player['name']} z protokołem v{protocol}")


def live_moves_snapshot(move):
    with live_lock:
        previous = list(live_status.get('moves') or [])
    previous.append(dict(move))
    return previous[-200:]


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


class TournamentPreflightError(RuntimeError):
    """Tournament cannot start until every entrant is independently ready."""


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
    for entry in entries:
        reasons = list(entry['blockers'])
        if phone_mode:
            try:
                model = _version_record(entry['version_id'])
                sha = model.get('sha256')
                if protocol_error is not None:
                    raise ValueError(protocol_error)
                if phone_delivery.find_ready_worker(sha, required_protocol) is None:
                    raise ValueError('no ready matching phone')
            except (KeyError, TypeError, ValueError, RuntimeError, OSError, sqlite3.Error):
                reasons.append(protocol_error or f'brak gotowego telefonu z wymaganym lokalnym modelem i protokołem v{required_protocol}')
                runtime_available = False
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
        entry['runtime_available'] = runtime_available
        entry['download_on_demand'] = bool(
            not reasons and entry.get('download_on_demand') and
            entry.get('manifest_ready') and entry.get('license_verified'))
        entry['draft_download_on_demand'] = bool(
            not reasons and entry.get('draft_download_on_demand'))
        entry['blockers'] = reasons
        entry['ready_to_start'] = not reasons
        if reasons:
            blocked.append({'model_id': entry['model_id'], 'name': entry['name'],
                            'reasons': reasons})
    return {'tournament_id': tournament_id, 'ready': not blocked,
            'runtime_available': runtime_available, 'entrants': entries,
            'blocked': blocked}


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
        phone_inference_enabled = os.environ.get('ARENA_PHONE_INFERENCE_ENABLED') == '1'
        phone_move_provider = None
        if phone_inference_enabled:
            from remote_worker_phone_move_provider import ArenaPhonePoolProvider

            def report_phone_assignment(worker_id, job_id, fen, player):
                # Arena controls the FEN and worker association: this event
                # powers the Android read-only board, NOT local phone state.
                set_live(
                    'generating', 'Model oblicza ruch na telefonie',
                    worker_id=worker_id, job_id=job_id, fen=fen,
                    model=player.get('name'), white=runtime_context.get('white'),
                    black=runtime_context.get('black'),
                    pairing_id=pairing['id'],
                )

            phone_move_provider = ArenaPhonePoolProvider(
                DB, on_assignment=report_phone_assignment,
            )
        game_runner = select_game_runner(
            'local',
            local_factory=lambda: engine_runner.SequentialChessRunner(
                tournament_runtime, move_provider=phone_move_provider,
            ),
        )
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
                _require_phone_pair_ready(phone_move_provider.delivery, white, black, variant)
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
            status = 'completed' if unfinished == 0 else ('stopped' if tournament_stop_event.is_set() else 'failed')
            c.execute('UPDATE tournaments SET status=? WHERE id=?', (status, tournament_id))
        set_live('completed' if status == 'completed' else status, 'Turniej zakończony' if status == 'completed' else ('Turniej wstrzymany; możliwe wznowienie' if status == 'stopped' else 'Turniej zakończony błędem'), tournament_id=tournament_id)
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
            raise TournamentPreflightError(_preflight_error_message(preflight))
        # Freeze the original roster only after all start checks passed. The
        # snapshot is immutable across stops, resumes, and process restarts.
        if row['parent_tournament_id'] is None:
            league.initialize_late_admission_quota(tournament_id)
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
        body = (ROOT / filename).read_bytes()
        self.send_response(code)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        self.wfile.write(body)
    def send_panel_asset(self, url_path):
        # Exact URL allowlist: never interpolate user input into a filesystem path.
        assets = {
            '/assets/arena.css': ('web/css/arena.css', 'text/css; charset=utf-8'),
            '/assets/arena.js': ('web/js/arena.js', 'text/javascript; charset=utf-8'),
            '/assets/panel-icons.js': ('web/js/panel-icons.js', 'text/javascript; charset=utf-8'),
            '/assets/navigation.js': ('web/js/navigation.js', 'text/javascript; charset=utf-8'),
            '/assets/navigation.css': ('web/css/navigation.css', 'text/css; charset=utf-8'),
            '/assets/board-redesign.css': ('web/css/board-redesign.css', 'text/css; charset=utf-8'),
            '/assets/remote-workers.css': ('web/css/remote-workers.css', 'text/css; charset=utf-8'),
            '/assets/remote-workers.js': ('web/js/remote-workers.js', 'text/javascript; charset=utf-8'),
        }
        for style in ('cburnett', 'merida', 'shapes', 'chessnut'):
            for color in 'wb':
                for piece in 'KQRBNP':
                    name = color + piece + '.svg'
                    assets[f'/assets/pieces/{style}/{name}'] = (f'web/pieces/{style}/{name}', 'image/svg+xml')
        entry = assets.get(url_path)
        if entry is None:
            self.send_error(404)
            return
        filename, content_type = entry
        body = (ROOT / filename).read_bytes()
        self.send_response(200)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        self.wfile.write(body)
    def authenticated_user(self):
        return arena_auth.session_user(self.headers.get('Cookie'))
    def do_GET(self):
        raw_path = self.path
        path = _route_path(raw_path)
        user = self.authenticated_user()
        if path == '/api/auth/status':
            self.send_json({'authenticated': bool(user), 'username': user})
            return
        if path == '/login':
            if user:
                self.send_response(303); self.send_header('Location', '/'); self.end_headers()
            else:
                self.send_html_file('login.html')
            return
        if path == '/' and not user:
            self.send_html_file('login.html')
            return
        if not user:
            self.send_json({'error': 'Wymagane logowanie', 'login_url': '/login'}, 401)
            return
        if path == '/api/remote-workers/metrics':
            try:
                self.send_json({'period': 'all', 'workers': remote_worker_metrics.WorkerMetrics(DB).summary()})
            except Exception:
                self.send_json({'error': 'Nie udało się odczytać statystyk agentów'}, 500)
            return
        if path == '/api/remote-workers/registry':
            try:
                self.send_json(registry_snapshot(DB))
            except sqlite3.Error:
                self.send_json({'error': 'Nie udało się odczytać rejestru Workerów'}, 503)
            return
        if path == '/remote-workers':
            self.send_html_file('remote_workers.html')
            return
        if path == '/api/remote-workers/versions':
            try:
                self.send_json(remote_worker_version_reports.latest_version_reports(DB))
            except sqlite3.Error:
                self.send_json({'error': 'Nie udało się odczytać raportów wersji'}, 503)
            return
        if path.startswith('/assets/'):
            self.send_panel_asset(path)
            return
        if path == '/api/model-permissions':
            try:
                with league.connect() as c:
                    self.send_json(model_permissions.list_permissions(c))
            except Exception as exc:
                self.send_json({'error': str(exc)}, 500)
        elif path.startswith('/api/models/search'):
            try:
                from urllib.parse import urlparse, parse_qs
                query = parse_qs(urlparse(raw_path).query).get('q',[''])[0]
                self.send_json(search_hf_models(query))
            except Exception as e:
                self.send_json({'error':str(e)}, 422)
        elif path == '/api/model-review-submissions':
            try:
                with league.connect() as c:
                    self.send_json(model_review_submissions.list_submissions(c))
            except Exception as e:
                self.send_json({'error': str(e)}, 500)
        elif path == '/api/state':
            with lock: self.send_json(state())
        elif path == '/api/live':
            self.send_json(get_live())
        elif path == '/api/tournament-notifications':
            try:
                events = _read_tournament_events()
                with league.connect() as c:
                    inbox = tournament_notifications.read_inbox(c, user, events)
                self.send_json(inbox)
            except (OSError, sqlite3.Error):
                self.send_json({'error': 'Powiadomienia są chwilowo niedostępne.'}, 503)
        elif path == '/api/tournament-events':
            try:
                page = _event_journal(urlsplit(raw_path).query)
                if page is None:
                    self.send_json({'error': 'Strona wygasła. Odczytaj dziennik od początku.'}, 409)
                else:
                    self.send_json(page)
            except ValueError:
                self.send_json({'error': 'Nieprawidłowe filtry lub kursor dziennika.'}, 400)
            except OSError:
                self.send_json({'error': 'Dziennik zdarzeń jest niedostępny.'}, 503)
        elif path == '/api/games':
            with sqlite3.connect(DB) as c:
                c.row_factory = sqlite3.Row
                rows = c.execute('''SELECT id,started_at,white_model,black_model,result,move_count,
                    avg_move_seconds,adjudication_status,adjudication_json,inference_metadata_json,failure_reason,
                    failure_fen,failure_color,failure_side_to_move,failure_model_id
                    FROM games ORDER BY id DESC LIMIT 30''').fetchall()
            games = []
            for row in rows:
                item = dict(row, white=row['white_model'], black=row['black_model'],
                            moves=row['move_count'], avg_seconds=round(row['avg_move_seconds'],3))
                try:
                    move_metadata = json.loads(item.get('inference_metadata_json') or '[]')
                except (TypeError, json.JSONDecodeError):
                    move_metadata = []
                item['arbiter_interventions'] = sum(
                    1 for move in move_metadata
                    if isinstance(move, dict) and move.get('arbiter_intervention')
                ) if isinstance(move_metadata, list) else 0
                item.pop('inference_metadata_json', None)
                games.append(item)
            self.send_json(games)
        elif path.startswith('/api/games/') and path.endswith('/pgn'):
            try:
                game_id = int(path.split('/')[3])
                with sqlite3.connect(DB) as c:
                    row = c.execute('SELECT pgn FROM games WHERE id=?', (game_id,)).fetchone()
                if row is None:
                    self.send_error(404, 'Nie znaleziono zapisanej partii')
                else:
                    body = row[0].encode('utf-8')
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/x-chess-pgn; charset=utf-8')
                    self.send_header('Content-Disposition', f'inline; filename="game-{game_id}.pgn"')
                    self.send_header('Content-Length', str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
            except ValueError:
                self.send_json({'error': 'Nieprawidłowy identyfikator partii'}, 422)
        elif path.startswith('/api/games/'):
            try:
                game_id = int(path.rsplit('/', 1)[1])
                with sqlite3.connect(DB) as c:
                    c.row_factory = sqlite3.Row
                    row = c.execute('''SELECT id,started_at,ended_at,white_model,black_model,result,pgn,
                        move_count,tournament_id,pairing_id,adjudication_status,adjudication_json,
                        inference_metadata_json,failure_reason,failure_fen,failure_color,failure_side_to_move,failure_model_id
                        FROM games WHERE id=?''', (game_id,)).fetchone()
                if row is None:
                    self.send_json({'error': 'Nie znaleziono zapisanej partii'}, 404)
                else:
                    payload = dict(row)
                    try:
                        move_metadata = json.loads(payload.get('inference_metadata_json') or '[]')
                    except (TypeError, json.JSONDecodeError):
                        move_metadata = []
                    payload['arbiter_events'] = [
                        {'ply': item.get('ply'), 'color': item.get('color'),
                         'model': item.get('model'), 'signal': item.get('arbiter_signal'),
                         'response': item.get('arbiter_response'), 'response_seconds': item.get('seconds'),
                         'selected_move': item.get('uci')}
                        for item in move_metadata if item.get('arbiter_intervention')
                    ] if isinstance(move_metadata, list) else []
                    self.send_json(payload)
            except ValueError:
                self.send_json({'error': 'Nieprawidłowy identyfikator partii'}, 422)
        elif path == '/api/models':
            with league.connect() as c:
                rows = c.execute('''SELECT m.id,m.name,m.format,m.active,v.id AS version_id,v.filename,v.sha256,v.size_bytes,v.status,v.license,v.license_verified,v.source,v.managed_copy,v.draft_filename,v.draft_sha256,v.draft_size_bytes,v.draft_status,v.draft_managed_copy,v.metadata_json
                  FROM league_models m LEFT JOIN model_versions v ON v.id=(SELECT MAX(id) FROM model_versions WHERE model_id=m.id)
                  ORDER BY m.name''').fetchall()
            models = []
            for row in rows:
                item = dict(row)
                try:
                    metadata = json.loads(item.pop('metadata_json') or '{}')
                    item['license_evidence'] = metadata.get('license_evidence')
                    item['inference'] = league.normalize_inference_config(metadata)
                    item['token_budget'] = league.token_budget_info(
                        item.get('sha256'), item.get('draft_sha256'), metadata)
                except (TypeError, json.JSONDecodeError, ValueError):
                    item['license_evidence'] = None
                    item['inference'] = {'thinking': False}
                    item.pop('metadata_json', None)
                models.append(item)
            self.send_json(models)
        elif path == '/api/hf-candidates/review':
            try:
                from urllib.parse import urlparse, parse_qs
                params = parse_qs(urlparse(raw_path).query)
                catalog_id = params.get('catalog_id', [''])[0]
                revision = params.get('revision', [''])[0]
                with league.connect() as c:
                    review = hf_candidate_reviews.get(c, catalog_id, revision)
                self.send_json(review if review is not None else {'review': None, 'workflow_status': 'not_started'})
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                self.send_json({'error': str(exc)}, 422)
        elif path == '/api/hf-candidates/review-queue':
            try:
                with league.connect() as c:
                    self.send_json(hf_candidate_reviews.list_proposals(c))
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                self.send_json({'error': str(exc)}, 422)
        elif path == '/api/hf-candidates/audit-queue':
            try: self.send_json(hf_candidate_queue.snapshot())
            except (OSError, ValueError) as exc: self.send_json({'error': str(exc)}, 503)
        elif path == '/api/hf-candidates/hardware':
            try: self.send_json(hf_candidate_queue.hardware_snapshot())
            except (OSError, ValueError) as exc: self.send_json({'error': str(exc)}, 503)
        elif path == '/api/hf-candidates/runtime-preflight':
            try: self.send_json(hf_candidate_runtime.snapshot())
            except (OSError, ValueError) as exc: self.send_json({'error': str(exc)}, 503)
        elif path == '/api/hf-candidates/runtime-jobs':
            try: self.send_json(runtime_executor.snapshot())
            except (OSError, ValueError) as exc: self.send_json({'error': str(exc)}, 503)
        elif path == '/api/hf-candidates/download-plan':
            try: self.send_json(hf_candidate_downloads.plan_snapshot())
            except (OSError, ValueError) as exc: self.send_json({'error': str(exc)}, 422)
        elif path == '/api/hf-candidates/download-history':
            try: self.send_json({'jobs': hf_candidate_downloads.history()})
            except (OSError, ValueError) as exc: self.send_json({'error': str(exc)}, 422)
        elif path == '/api/hf-candidates/download-events':
            try:
                from urllib.parse import urlparse, parse_qs
                job_id = parse_qs(urlparse(raw_path).query).get('job_id', [''])[0]
                self.send_json({'events': hf_candidate_downloads.events(job_id)} if job_id else {'error': 'Brak job_id'}, 200 if job_id else 422)
            except (OSError, ValueError) as exc: self.send_json({'error': str(exc)}, 422)
        elif path == '/api/hf-candidates/download-files':
            try:
                from urllib.parse import urlparse, parse_qs
                catalog_id = parse_qs(urlparse(raw_path).query).get('catalog_id', [''])[0]
                self.send_json(hf_candidate_downloads.list_files(catalog_id))
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                self.send_json({'error': str(exc)}, 422)
        elif path == '/api/hf-candidates/download-jobs':
            try:
                from urllib.parse import urlparse, parse_qs
                job_id = parse_qs(urlparse(raw_path).query).get('job_id', [''])[0]
                job = hf_candidate_downloads.get(job_id) if job_id else hf_candidate_downloads.current()
                self.send_json(job if job else {'error': 'Nie znaleziono zadania.'}, 200 if job else 404)
            except (OSError, ValueError) as exc:
                self.send_json({'error': str(exc)}, 422)
        elif path == '/api/hf-candidates/audit':
            try:
                from urllib.parse import urlparse, parse_qs
                params = parse_qs(urlparse(raw_path).query)
                catalog_id = params.get('catalog_id', [''])[0]
                revision = params.get('revision', [''])[0]
                with league.connect() as c:
                    report = hf_candidate_audit.get_report(c, catalog_id, revision)
                if report is None:
                    self.send_json({'error': 'Brak zapisanego audytu dla tej rewizji.'}, 404)
                else:
                    self.send_json(report)
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                self.send_json({'error': str(exc)}, 422)
        elif path == '/api/hf-candidates':
            try:
                items = hf_candidate_audit.load_catalog()
                with league.connect() as c:
                    reports = hf_candidate_audit.list_reports(c)
                    reviews = hf_candidate_reviews.list_reviews(c)
                report_map = {(x['catalog_id'], x['revision']): x for x in reports}
                review_map = {(x['catalog_id'], x['revision']): x for x in reviews}
                result = []
                for item in items:
                    row = {key: item.get(key) for key in ('catalog_id','arena_model_id','display_name','repo_id','revision','audited_revision','declared_license_tag','gated','source_status','metadata_status','license_review_status','technical_readiness','admission_status')}
                    key = (item.get('catalog_id'), item.get('revision') or item.get('audited_revision'))
                    row['last_audit'] = report_map.get(key)
                    row['last_review'] = review_map.get(key)
                    result.append(row)
                self.send_json(result)
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                self.send_json({'error': str(exc)}, 503)
        elif path == '/api/model-admission':
            try:
                with league.connect() as c:
                    self.send_json(model_admission.list_decisions(c))
            except (model_allowlist.AllowlistError, OSError, ValueError) as exc:
                self.send_json({'error': str(exc)}, 503)
        elif path == '/api/league':
            self.send_json(league.elo_ratings('PURE_AI'))
        elif path == '/api/league/engine':
            self.send_json(league.elo_ratings('AI_ENGINE'))
        elif path == '/api/storage':
            status = league.storage_status()
            managed = model_store.MANAGED_DIR
            managed.mkdir(mode=0o700, parents=True, exist_ok=True)
            status['managed_directory'] = str(managed)
            status['managed_models'] = [
                {'filename': p.name, 'size_bytes': p.stat().st_size}
                for p in sorted(managed.glob('*.gguf')) if p.is_file()
            ]
            status['managed_free_bytes'] = __import__('shutil').disk_usage(managed).free
            self.send_json(status)
        elif re.fullmatch(r'/api/tournaments/[1-9][0-9]{0,17}/statistics', path):
            try:
                query = parse_query(urlsplit(raw_path).query, keep_blank_values=True, max_num_fields=1, strict_parsing=True)
                if query and list(query) != ['stage']:
                    raise ValueError('Nieprawidłowy filtr.')
                stage = query.get('stage', ['league'])[0]
                with league.connect() as c:
                    c.execute('BEGIN')
                    self.send_json(tournament_statistics.read_statistics(c, int(path.split('/')[3]), stage))
            except KeyError:
                self.send_json({'error': 'Nie znaleziono turnieju.'}, 404)
            except ValueError:
                self.send_json({'error': 'Nieprawidłowy filtr statystyk.'}, 400)
        elif path.startswith('/api/tournaments/') and path.endswith('/view'):
            try:
                tournament_id = int(path.split('/')[3])
                view = league.tournament_view(tournament_id, get_live())
                with league.connect() as c:
                    c.execute('BEGIN')
                    view['eta'] = tournament_eta.estimate(c, view)
                self.send_json(view)
            except KeyError as exc:
                self.send_json({'error': str(exc)}, 404)
            except (ValueError, IndexError):
                self.send_json({'error': 'Nieprawidłowy identyfikator turnieju'}, 422)
        elif path.startswith('/api/tournaments/') and path.endswith('/preflight'):
            try:
                tournament_id = int(path.split('/')[3])
                with league.connect() as c:
                    exists = c.execute('SELECT 1 FROM tournaments WHERE id=?', (tournament_id,)).fetchone()
                if not exists:
                    self.send_json({'error': 'Nie znaleziono turnieju'}, 404)
                else:
                    self.send_json(tournament_preflight(tournament_id))
            except (ValueError, IndexError):
                self.send_json({'error': 'Nieprawidłowy identyfikator turnieju'}, 422)
        elif path == '/api/tournaments':
            with league.connect() as c:
                rows = c.execute('''SELECT t.id,t.name,t.format,t.status,t.created_at,
                    (SELECT COUNT(*) FROM tournament_pairings p WHERE p.tournament_id=t.id AND p.stage='league') AS games_planned,
                    (SELECT COUNT(*) FROM tournament_pairings p WHERE p.tournament_id=t.id AND p.stage='draft') AS draft_games_played_or_planned,
                    (SELECT COUNT(DISTINCT p.id)
                     FROM tournament_pairings p
                     JOIN games g ON g.id=p.game_id
                       AND g.tournament_id=p.tournament_id
                       AND g.pairing_id=p.id
                     WHERE p.tournament_id=t.id
                       AND p.status='completed'
                       AND g.result IN ('1-0','0-1','1/2-1/2')) AS completed_games,
                    (SELECT COUNT(*) FROM tournament_entries e WHERE e.tournament_id=t.id) AS players,
                    t.qualification_percent,t.resume_blocked,t.initial_entrant_count,t.late_admission_limit,
                    t.late_admission_used,t.parent_tournament_id,t.admission_batch_id,
                    EXISTS(SELECT 1 FROM tournament_checkpoints cp WHERE cp.tournament_id=t.id) AS has_checkpoint,
                    CASE WHEN t.rules_version='2' THEN
                      (SELECT COUNT(*) FROM tournament_entries e WHERE e.tournament_id=t.id) *
                      ((SELECT COUNT(*) FROM tournament_entries e WHERE e.tournament_id=t.id)-1) +
                      MAX(1,COALESCE((SELECT COUNT(*) FROM tournament_seeds q WHERE q.tournament_id=t.id),CAST(((SELECT COUNT(*) FROM tournament_entries e WHERE e.tournament_id=t.id)*t.qualification_percent+99)/100 AS INTEGER)))-1
                    ELSE (SELECT COUNT(*) FROM tournament_pairings p WHERE p.tournament_id=t.id) END AS total_games_planned
                    FROM tournaments t ORDER BY t.id DESC''').fetchall()
            self.send_json([dict(x) for x in rows])
        elif path.startswith('/api/passkey-tests'):
            from urllib.parse import urlparse, parse_qs
            tid = parse_qs(urlparse(raw_path).query).get('tournament_id', [None])[0]
            with sqlite3.connect(DB) as c:
                c.row_factory = sqlite3.Row
                rows = c.execute('SELECT tournament_id,model_id,model_name,question_no,question,status,answer,elapsed_seconds,created_at FROM passkey_test_answers' + (' WHERE tournament_id=?' if tid else '') + ' ORDER BY tournament_id,model_name,question_no', ((int(tid),) if tid else ())).fetchall()
            self.send_json([dict(x) for x in rows])
        elif path == '/api/export/pgn':
            with sqlite3.connect(DB) as c:
                rows = c.execute('SELECT pgn FROM games ORDER BY id').fetchall()
            body = ('\n\n'.join(row[0].strip() for row in rows if row[0].strip()) + ('\n' if rows else '')).encode('utf-8')
            self.send_response(200); self.send_header('Content-Type', 'application/x-chess-pgn; charset=utf-8')
            self.send_header('Content-Disposition', 'attachment; filename="ai-chess-arena.pgn"')
            self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)
        elif path == '/api/export/csv':
            output = io.StringIO(newline='')
            writer = csv.writer(output)
            writer.writerow(['id','started_at','ended_at','white_model','black_model','result','move_count','illegal_attempts','avg_move_seconds','pgn'])
            with sqlite3.connect(DB) as c:
                for row in c.execute('SELECT id,started_at,ended_at,white_model,black_model,result,move_count,illegal_attempts,avg_move_seconds,pgn FROM games ORDER BY id'):
                    writer.writerow(row)
            body = output.getvalue().encode('utf-8-sig')
            self.send_response(200); self.send_header('Content-Type', 'text/csv; charset=utf-8')
            self.send_header('Content-Disposition', 'attachment; filename="ai-chess-arena.csv"')
            self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)
        elif path == '/':
            self.send_html_file('index.html')
        else: self.send_error(404)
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
        global board, moves, timings, illegal_moves, running, started_at, last_error, last_move
        if path in worker_telemetry_http.ROUTES:
            try:
                payload = self._read_worker_request(path)
                worker_id, token = worker_telemetry_http.request_identity(path, payload)
                if not remote_worker_tokens.WorkerTokenStore(DB).authenticate(worker_id, token):
                    raise WorkerRequestError(401)
                self._admit_worker_identity(path, worker_id)
                store = worker_telemetry.WorkerTelemetryStore(DB)
                self.send_json(worker_telemetry_http.reply(path, payload, store))
            except WorkerRequestError as exc:
                self._reject_worker_request(exc)
            except worker_telemetry.TelemetryConsentDenied:
                self.send_json({'error': 'Brak bieżącej zgody na telemetrię'}, 403)
            except PermissionError:
                self.send_json({'error': 'Poświadczenie Workera zostało odrzucone'}, 401)
            except worker_telemetry.TelemetryConflict:
                self.send_json({'error': 'Konflikt stanu telemetrii'}, 409)
            except ValueError:
                self.send_json({'error': 'Nieprawidłowy raport telemetrii'}, 400)
            except sqlite3.Error:
                self.send_json({'error': 'Telemetria jest chwilowo niedostępna'}, 503)
            return
        if path == '/api/remote-workers/authenticate':
            # Token-only authentication; issuance is admin-only and offline.
            try:
                payload = self._read_worker_request(path)
                if set(payload) != {'worker_id', 'token'}:
                    raise WorkerRequestError(400)
                worker_id, token = payload['worker_id'], payload['token']
                if not remote_worker_tokens.WorkerTokenStore(DB).authenticate(worker_id, token):
                    self.send_json({'authenticated': False}, 401)
                    return
                self._admit_worker_identity(path, worker_id)
                self.send_json({'authenticated': True, 'worker_id': worker_id})
            except WorkerRequestError as exc:
                self._reject_worker_request(exc)
            except Exception:
                self.send_json({'error': 'Błąd uwierzytelniania'}, 500)
            return
        if path == '/api/remote-workers/version-report':
            try:
                payload = self._read_worker_request(path)
                if payload.keys() != {'worker_id', 'token', 'nonce', 'report'}:
                    raise WorkerRequestError(400)
                worker_id, nonce = payload['worker_id'], payload['nonce']
                if not isinstance(nonce, str) or not re.fullmatch(r'[0-9a-f]{32}', nonce):
                    raise WorkerRequestError(400)
                status, received_at = remote_worker_version_reports.record_version_report(
                    DB, worker_id, payload['token'], payload['report'],
                    admit_identity=lambda: self._admit_worker_identity(path, worker_id),
                )
                self.send_json({'authenticated': True, 'source': 'coordinator',
                                'worker_id': worker_id, 'nonce': nonce, 'report_id': payload['report']['report_id'],
                                'status': status, 'received_at': received_at})
            except WorkerRequestError as exc:
                self._reject_worker_request(exc)
            except PermissionError:
                self.send_json({'error': 'Brak autoryzacji Workera'}, 401)
            except remote_worker_version_reports.VersionReportConflict:
                self.send_json({'error': 'Raport wersji jest nieaktualny lub sprzeczny'}, 409)
            except ValueError:
                self.send_json({'error': 'Nieprawidłowy raport wersji'}, 400)
            except sqlite3.Error:
                self.send_json({'error': 'Nie udało się zapisać raportu wersji'}, 503)
            return
        if path == '/api/remote-workers/job':
            # Read-only: only a previously assigned, pinned manifest is visible.
            try:
                payload = self._read_worker_request(path)
                if set(payload) != {'worker_id', 'token'}:
                    raise WorkerRequestError(401)
                worker_id, token = payload['worker_id'], payload['token']
                if not remote_worker_tokens.WorkerTokenStore(DB).authenticate(worker_id, token):
                    raise WorkerRequestError(401)
                self._admit_worker_identity(path, worker_id)
                job = remote_worker_job_delivery.AuthenticatedJobDelivery(DB).retrieve(
                    worker_id, token, require_inference_manifest=True)
                self.send_json({'job': job})
            except WorkerRequestError as exc:
                self._reject_worker_request(exc)
            except (ValueError, TypeError):
                self.send_json({'error': 'Nieprawidłowe poświadczenia lub żądanie'}, 401)
            except Exception:
                self.send_json({'error': 'Zadania są chwilowo niedostępne'}, 503)
            return
        # Opt-in Android Worker API; never accept browser/admin sessions.
        from remote_worker_phone_api import ROUTES, handle_phone_request
        if path in ROUTES:
            if os.environ.get('ARENA_PHONE_WORKER_API_ENABLED') != '1':
                self.close_connection = True
                self.send_json({'error': 'Android Worker API nie jest jeszcze włączone'}, 503)
                return
            try:
                payload = self._read_worker_request(path)
            except WorkerRequestError as exc:
                self._reject_worker_request(exc)
                return
            with live_lock:
                worker_live_snapshot = dict(live_status)
            handle_phone_request(self, path, DB, worker_live_snapshot, payload=payload,
                                 admit_identity=self._admit_worker_identity)
            return
        if path == '/api/auth/login':
            if not arena_auth.is_configured():
                self.send_json({'error': 'Logowanie nie zostało skonfigurowane na serwerze.'}, 503)
                return
            if not arena_auth.origin_allowed(self.headers.get('Origin')):
                self.send_json({'error': 'Odrzucono żądanie spoza dozwolonej domeny.'}, 403)
                return
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if length < 1 or length > 4096:
                    raise ValueError('Nieprawidłowy rozmiar żądania logowania')
                payload = json.loads(self.rfile.read(length))
                if not isinstance(payload, dict):
                    raise ValueError('Nieprawidłowe dane logowania')
                username = payload.get('username', '')
                password = payload.get('password', '')
                if not isinstance(username, str) or not isinstance(password, str):
                    raise ValueError('Nieprawidłowe dane logowania')
                if len(username) > 128 or len(password) > 1024:
                    raise ValueError('Dane logowania przekraczają dozwoloną długość')
                remote_key = arena_auth.client_key(
                    self.headers.get('X-Forwarded-For'), self.client_address[0])
                ok, reason = arena_auth.check_login(username, password, remote_key)
                if not ok:
                    if reason == 'rate_limited':
                        self.send_json({'error': 'Zbyt wiele prób logowania. Spróbuj ponownie za 10 minut.'}, 429)
                    else:
                        self.send_json({'error': 'Nieprawidłowy login lub hasło.'}, 401)
                    return
                token = arena_auth.create_session_token(username)
                self.send_json({'ok': True}, 200, [('Set-Cookie', arena_auth.session_cookie(token))])
            except (ValueError, json.JSONDecodeError) as exc:
                self.send_json({'error': str(exc)}, 400)
            return
        if path == '/api/remote-workers/journal-init-acquire':
            try:
                payload = self._read_worker_request(path)
                required = {'worker_id', 'token', 'nonce'}
                if not required <= payload.keys() <= required | {'retry', 'baseline_version'}:
                    raise WorkerRequestError(400)
                if 'retry' in payload and payload['retry'] is not True:
                    raise WorkerRequestError(400)
                version = payload.get('baseline_version')
                if 'baseline_version' in payload and (type(version) is not int or not 0 < version < 2**63):
                    raise WorkerRequestError(400)
                nonce = payload['nonce']
                if not isinstance(nonce, str) or not re.fullmatch(r'[0-9a-f]{32}', nonce):
                    raise WorkerRequestError(400)
                hosts = self.headers.get_all('Host') or []
                if len(hosts) != 1 or not hosts[0].isascii() or not re.fullmatch(r'[A-Za-z0-9.:[\]-]{1,255}', hosts[0]):
                    raise WorkerRequestError(400)
                result = remote_worker_job_registry.WorkerJobRegistry(DB).acquire_journal_init(
                    payload['worker_id'], payload['token'], nonce, origin=f'https://{hosts[0].lower()}',
                    retry=payload.get('retry', False), baseline_version=version,
                    admit=lambda worker_id: self._admit_worker_identity(path, worker_id))
                if result is None:
                    self.send_json({'error': 'Brak autoryzacji'}, 401)
                else:
                    self.send_json(result)
            except WorkerRequestError as exc:
                self._reject_worker_request(exc)
            except ValueError:
                self.send_json({'error': 'Inicjalizacja zablokowana'}, 409)
            except Exception:
                self.send_json({'error': 'Nie można potwierdzić blokady'}, 503)
            return
        if path == '/api/remote-workers/journal-init-complete':
            try:
                payload = self._read_worker_request(path)
                if set(payload) != {'worker_id', 'token', 'nonce', 'pair_marker', 'origin'}:
                    raise WorkerRequestError(400)
                origin = payload['origin']
                nonce = payload['nonce']
                marker = payload['pair_marker']
                if (not isinstance(origin, str) or not origin.isascii() or origin != origin.lower()
                        or not isinstance(nonce, str) or not re.fullmatch(r'[0-9a-f]{32}', nonce)
                        or not isinstance(marker, str) or not re.fullmatch(r'[0-9a-f]{64}', marker)):
                    raise WorkerRequestError(400)
                # Bind the installation marker to the HTTPS authority used by
                # the native client. Do not trust forwarding headers.
                hosts = self.headers.get_all('Host') or []
                if len(hosts) != 1 or origin.lower() != f'https://{hosts[0].lower()}':
                    raise WorkerRequestError(400)
                result = remote_worker_job_registry.WorkerJobRegistry(DB).complete_journal_init(
                    payload['worker_id'], payload['token'], nonce, marker, origin=origin,
                    admit=lambda worker_id: self._admit_worker_identity(path, worker_id))
                if result is None:
                    self.send_json({'error': 'Brak autoryzacji'}, 401)
                else:
                    self.send_json(result)
            except WorkerRequestError as exc:
                self._reject_worker_request(exc)
            except ValueError:
                self.send_json({'error': 'Zatwierdzenie inicjalizacji zablokowane'}, 409)
            except Exception:
                self.send_json({'error': 'Nie można zatwierdzić inicjalizacji'}, 503)
            return
        if path == '/api/remote-workers/update-journal-evidence':
            try:
                payload = self._read_worker_request(path)
                if set(payload) != {'worker_id', 'token', 'nonce'}:
                    raise WorkerRequestError(400)
                nonce = payload['nonce']
                if not isinstance(nonce, str) or not re.fullmatch(r'[0-9a-f]{32}', nonce):
                    raise WorkerRequestError(400)
                evidence = remote_worker_job_registry.WorkerJobRegistry.journal_evidence(
                    DB, payload['worker_id'], payload['token'], nonce,
                    admit=lambda worker_id: self._admit_worker_identity(path, worker_id))
                if evidence is None:
                    self.send_json({'error': 'Brak autoryzacji'}, 401)
                else:
                    self.send_json(evidence)
            except WorkerRequestError as exc:
                self._reject_worker_request(exc)
            except Exception:
                self.send_json({'error': 'Nie można potwierdzić stanu dzienników'}, 503)
            return
        if path == '/api/remote-workers/update-safety':
            # Advisory state only; no install permission or state transition.
            try:
                payload = self._read_worker_request(path)
                if set(payload) != {'worker_id', 'token', 'nonce'}:
                    raise WorkerRequestError(400)
                worker_id, token, nonce = payload['worker_id'], payload['token'], payload['nonce']
                # Random nonce binds this *authenticated* coordinator snapshot
                # to one requester. Never mint/echo a nonce on auth failure.
                if not isinstance(nonce, str) or not re.fullmatch(r'[0-9a-f]{32}', nonce):
                    raise WorkerRequestError(400)
                if not remote_worker_tokens.WorkerTokenStore(DB).authenticate(worker_id, token):
                    self.send_json({'error': 'Brak autoryzacji'}, 401)
                    return
                self._admit_worker_identity(path, worker_id)
                registry = remote_worker_job_registry.WorkerJobRegistry(DB)
                state, active_tasks = registry.update_safety_snapshot(worker_id)
                self.send_json({
                    'state': state, 'authenticated': True,
                    'source': 'coordinator', 'worker_id': worker_id,
                    'nonce': nonce, 'active_tasks': active_tasks,
                    'checked_at_unix_ms': int(time.time() * 1000),
                    'install_allowed': False,
                    'reason': 'Instalacja wymaga niezależnej weryfikacji podpisu, wersji i ponownego stanu zadań',
                })
            except WorkerRequestError as exc:
                self._reject_worker_request(exc)
            except Exception:
                self.send_json({'error': 'Nie można potwierdzić stanu zadań'}, 500)
            return
        if path == '/api/remote-workers/update-resume-status':
            # Machine-token authenticated, read-only resume readiness.
            # Never issues a job lease or exposes an unverified checkpoint.
            try:
                payload = self._read_worker_request(path)
                if set(payload) != {'worker_id', 'token', 'nonce'}:
                    raise WorkerRequestError(400)
                worker_id, token, nonce = (
                    payload.get('worker_id'), payload.get('token'), payload.get('nonce'))
                if not isinstance(nonce, str) or not re.fullmatch(r'[0-9a-f]{32}', nonce):
                    raise ValueError('Invalid resume status nonce')
                if not remote_worker_tokens.WorkerTokenStore(DB).authenticate(worker_id, token):
                    self.send_json({'error': 'Brak autoryzacji'}, 401)
                    return
                self._admit_worker_identity(path, worker_id)
                from remote_worker_update_pause import WorkerUpdatePause
                snapshot = WorkerUpdatePause(DB).resume_status(worker_id)
                self.send_json({
                    'authenticated': True, 'source': 'coordinator',
                    'worker_id': worker_id, 'nonce': nonce,
                    'resume_available': False,
                    **snapshot,
                })
            except WorkerRequestError as exc:
                self._reject_worker_request(exc)
            except (ValueError, UnicodeError, json.JSONDecodeError):
                self.send_json({'error': 'Nieprawidłowe żądanie wznowienia'}, 400)
            except Exception:
                self.send_json({'error': 'Nie można potwierdzić wznowienia'}, 500)
            return
        if path in ('/api/remote-workers/update-reserve', '/api/remote-workers/update-release',
                     '/api/remote-workers/update-hold-status'):
            # These are coordinator transactions, not an APK installer.
            # The device must authenticate with its existing machine token.
            # The server NEVER permits installation or exposes signing keys.
            try:
                payload = self._read_worker_request(path)
                if set(payload) != {'worker_id', 'token', 'nonce', 'hold_token'}:
                    raise WorkerRequestError(400)
                worker_id, token, nonce = (
                    payload.get('worker_id'), payload.get('token'), payload.get('nonce'))
                if not isinstance(nonce, str) or not re.fullmatch(r'[0-9a-f]{32}', nonce):
                    raise ValueError('Invalid update transaction nonce')
                if not remote_worker_tokens.WorkerTokenStore(DB).authenticate(worker_id, token):
                    self.send_json({'error': 'Brak autoryzacji'}, 401)
                    return
                self._admit_worker_identity(path, worker_id)
                registry = remote_worker_job_registry.WorkerJobRegistry(DB)
                if path == '/api/remote-workers/update-reserve':
                    # A client-generated CSPRNG hold token is journaled in the
                    # Android secure store BEFORE the network request. On lost
                    # responses the client can recover without server secrets.
                    proposed_token = payload.get('hold_token')
                    if not isinstance(proposed_token, str) or not re.fullmatch(r'[0-9a-f]{64}', proposed_token):
                        raise ValueError('Missing or malformed pre-journaled hold token')
                    hold_token = registry.reserve_update(
                        worker_id, hold_token=proposed_token, machine_token=token,
                    )
                    self.send_json({
                        'state': 'reserved', 'authenticated': True,
                        'source': 'coordinator', 'worker_id': worker_id,
                        'nonce': nonce, 'hold_token': hold_token,
                        'expires_at_unix_ms': int((time.time() + 300) * 1000),
                        'install_allowed': False,
                    })
                elif path == '/api/remote-workers/update-hold-status':
                    hold_token = payload.get('hold_token')
                    reservation_state = registry.inspect_update_hold(
                        worker_id, hold_token, machine_token=token,
                    )
                    self.send_json({
                        'state': reservation_state, 'authenticated': True,
                        'source': 'coordinator', 'worker_id': worker_id,
                        'nonce': nonce, 'install_allowed': False,
                    })
                else:
                    hold_token = payload.get('hold_token')
                    hold_sha256, released_at = registry.release_update_hold(
                        worker_id, hold_token, machine_token=token,
                    )
                    self.send_json({
                        'state': 'unknown', 'released': True,
                        'authenticated': True, 'source': 'coordinator',
                        'worker_id': worker_id, 'nonce': nonce,
                        'install_allowed': False,
                        'hold_sha256': hold_sha256, 'released_at_unix_ms': released_at,
                    })
            except WorkerRequestError as exc:
                self._reject_worker_request(exc)
            except PermissionError:
                self.send_json({'error': 'Brak autoryzacji'}, 401)
            except (ValueError, UnicodeError, json.JSONDecodeError):
                self.send_json({'error': 'Nieprawidłowy stan rezerwacji lub żądanie'}, 409)
            except Exception:
                self.send_json({'error': 'Nie można zmienić rezerwacji aktualizacji'}, 500)
            return
        if path == '/api/auth/logout':
            if not arena_auth.origin_allowed(self.headers.get('Origin')):
                self.send_json({'error': 'Odrzucono żądanie spoza dozwolonej domeny.'}, 403)
                return
            self.send_json({'ok': True}, 200, [('Set-Cookie', arena_auth.expired_cookie())])
            return
        user = self.authenticated_user()
        if not user:
            self.send_json({'error': 'Wymagane logowanie', 'login_url': '/login'}, 401)
            return
        if not arena_auth.origin_allowed(self.headers.get('Origin')):
            self.send_json({'error': 'Odrzucono żądanie spoza dozwolonej domeny.'}, 403)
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
                    result = start_tournament(int(payload.get('tournament_id', 0)))
                elif path == '/api/tournaments/admissions':
                    if tournament_thread and tournament_thread.is_alive():
                        raise RuntimeError('Najpierw bezpiecznie zatrzymaj aktywny turniej')
                    result = league.create_late_admission_batch(
                        int(payload.get('parent_tournament_id', 0)), payload.get('model_ids'))
                elif path == '/api/tournaments/entries':
                    if tournament_thread and tournament_thread.is_alive():
                        raise RuntimeError('Nie można zmieniać składu podczas aktywnego turnieju')
                    result = league.add_prestart_tournament_entries(
                        int(payload.get('tournament_id', 0)), payload.get('model_ids'))
                elif path == '/api/tournaments/stop':
                    active = bool(tournament_thread and tournament_thread.is_alive())
                    if active:
                        tournament_stop_event.set()
                        result = {'status': 'stop_requested', 'checkpoint_required': True}
                    else:
                        result = {'status': 'not_running'}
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
                running = True
                threading.Thread(target=autoplay_loop, daemon=True).start()
                self.send_json(state())
        elif path == '/api/stop':
            with lock: running = False; self.send_json(state())
        elif path == '/api/reset':
            with lock:
                running = False; board = EliminationBoard(); moves = []; timings = []; illegal_moves = 0
                started_at = time.time(); last_error = ''; last_move = None
                self.send_json(state())
        else: self.send_error(404)

if __name__ == '__main__':
    from remote_worker_coordinator_lock import CoordinatorLock
    DB.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Hold exclusive ownership before any database recovery or writes.
    _coordinator_lock = CoordinatorLock(DB).acquire()
    db_init()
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
            LOG_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
            _prune_jsonl(LIVE_EVENTS_LOG, LIVE_EVENT_RETENTION_SECONDS, 500)
            _prune_jsonl(MODEL_RESPONSES_LOG, MODEL_RESPONSE_RETENTION_SECONDS, 200)
            http_server = ThreadingHTTPServer((HOST, PORT), Handler)
            bound_host, bound_port = http_server.server_address[:2]
            print(f'Local AI Chess Arena: http://{bound_host}:{bound_port}', flush=True)
            _serve_http_until_shutdown(http_server, shutdown_requested)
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
