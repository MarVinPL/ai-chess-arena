"""Authenticated panel reads, including exports and static asset routing."""
import csv
import io
import json
import math
import re
import sqlite3
from urllib.parse import parse_qs as parse_query, urlsplit

import hf_candidate_audit
import hf_candidate_downloads
import hf_candidate_queue
import hf_candidate_reviews
import hf_candidate_runtime
import league
import model_admission
import model_allowlist
import model_permissions
import model_review_submissions
import model_store
import remote_worker_metrics
import remote_worker_version_reports
import runtime_executor
import tournament_eta
import tournament_notifications
import tournament_statistics
from remote_worker_registry import registry_snapshot


def _existing_game_columns(conn, wanted):
    available = {row[1] for row in conn.execute('PRAGMA table_info(games)').fetchall()}
    return [col for col in wanted if col in available]

_TELEMETRY_PGN_MOVE_NUM_RE = re.compile(r'^\d+\.(\.\.)?$')
_TELEMETRY_PGN_RESULTS = frozenset({'1-0', '0-1', '1/2-1/2', '*'})


def _telemetry_finite_non_neg(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0:
        return float(value)
    return None


def _telemetry_non_neg_int(value):
    if type(value) is int and value >= 0:
        return value
    return None


def _telemetry_clean_text(value):
    if isinstance(value, str):
        stripped = value.strip()
        if stripped:
            return stripped
    return None


def _telemetry_extract_pgn_sans(pgn_text):
    if not isinstance(pgn_text, str) or not pgn_text.strip():
        return []
    body_lines = []
    in_headers = True
    for line in pgn_text.replace('\r\n', '\n').replace('\r', '\n').split('\n'):
        stripped = line.strip()
        if in_headers:
            if re.match(r'^\[[A-Za-z0-9_]+\s+"[^"]*"\]$', stripped):
                continue
            if not stripped:
                continue
            in_headers = False
        body_lines.append(line)
    body = ' '.join(body_lines)
    body = re.sub(r'\{[^}]*\}', ' ', body)
    body = re.sub(r';[^\n]*', ' ', body)
    prev = None
    while body != prev:
        prev = body
        body = re.sub(r'\([^()]*\)', ' ', body)
    moves = []
    for token in body.split():
        if _TELEMETRY_PGN_MOVE_NUM_RE.match(token) or token in _TELEMETRY_PGN_RESULTS or token.startswith('$'):
            continue
        cleaned = re.sub(r'^\d+\.+', '', token).strip()
        if cleaned:
            moves.append(cleaned)
    return moves


def _telemetry_normalize_color(value):
    text = _telemetry_clean_text(value)
    if not text:
        return None
    low = text.lower()
    if low in ('white', 'w', 'białe'):
        return 'white'
    if low in ('black', 'b', 'czarne'):
        return 'black'
    return None


def _build_move_telemetry(raw_moves, *, pgn=None, move_times=None, white_model=None, black_model=None, default_worker=None):
    """Build normalized read-only per-move telemetry entries without mutating inputs."""
    pgn_sans = _telemetry_extract_pgn_sans(pgn)
    times = move_times if isinstance(move_times, list) else []

    def normalize_entry(raw, index, inferred_color=None):
        item = raw if isinstance(raw, dict) else {}
        ply = item.get('ply') if type(item.get('ply')) is int and item.get('ply') >= 1 else index + 1
        pgn_idx = ply - 1
        san = _telemetry_clean_text(item.get('san')) or (pgn_sans[pgn_idx] if 0 <= pgn_idx < len(pgn_sans) else None)
        uci = _telemetry_clean_text(item.get('uci'))
        color = _telemetry_normalize_color(item.get('color')) or _telemetry_normalize_color(item.get('by')) or inferred_color
        model = _telemetry_clean_text(item.get('model')) or _telemetry_clean_text(item.get('model_name'))
        if not model:
            if color == 'white':
                model = _telemetry_clean_text(white_model)
            elif color == 'black':
                model = _telemetry_clean_text(black_model)
        worker = (
            _telemetry_clean_text(item.get('worker_id'))
            or _telemetry_clean_text(item.get('worker_name'))
            or _telemetry_clean_text(item.get('worker'))
            or _telemetry_clean_text(default_worker)
        )
        seconds = None
        for key in ('seconds', 'elapsed_seconds', 'move_seconds', 'duration_seconds'):
            seconds = _telemetry_finite_non_neg(item.get(key))
            if seconds is not None:
                break
        if seconds is None and 0 <= pgn_idx < len(times):
            seconds = _telemetry_finite_non_neg(times[pgn_idx])

        response_ms = None
        for key in ('response_ms', 'elapsed_ms', 'latency_ms', 'duration_ms'):
            val = _telemetry_finite_non_neg(item.get(key))
            if val is not None:
                response_ms = int(round(val))
                break
        if response_ms is None and seconds is not None:
            response_ms = int(round(seconds * 1000.0))
        if seconds is None and response_ms is not None:
            seconds = response_ms / 1000.0

        illegal_attempts = None
        total_attempts = None
        observations = item.get('budget_observations')
        if isinstance(observations, list) and observations:
            valid_obs = [obs for obs in observations if isinstance(obs, dict)]
            if valid_obs:
                illegal_attempts = sum(1 for obs in valid_obs if obs.get('valid_move') is False)
                total_attempts = len(valid_obs)
        if illegal_attempts is None:
            for key in ('illegal_attempts', 'retries', 'invalid_attempts'):
                val = _telemetry_non_neg_int(item.get(key))
                if val is not None:
                    illegal_attempts = val
                    explicit_total = _telemetry_non_neg_int(item.get('total_attempts'))
                    total_attempts = explicit_total if (explicit_total is not None and explicit_total >= 1) else 1 + val
                    break

        tokens_per_second = None
        for key in ('tokens_per_second', 'effective_tokens_per_second', 'tok_s', 'tok_per_sec'):
            val = _telemetry_finite_non_neg(item.get(key))
            if val is not None and val > 0:
                tokens_per_second = round(val, 2)
                break
        if tokens_per_second is None and seconds and seconds > 0 and not item.get('arbiter_intervention'):
            if isinstance(observations, list) and observations:
                tokens = []
                valid_seq = True
                for expected_attempt, obs in enumerate(observations, 1):
                    if not isinstance(obs, dict):
                        valid_seq = False
                        break
                    if obs.get('attempt') not in (None, expected_attempt):
                        valid_seq = False
                        break
                    cnt = _telemetry_non_neg_int(obs.get('completion_tokens'))
                    if cnt is None:
                        valid_seq = False
                        break
                    tokens.append(cnt)
                if valid_seq and observations[-1].get('valid_move') is True and sum(tokens) > 0:
                    tokens_per_second = round(sum(tokens) / seconds, 2)
            if tokens_per_second is None:
                for key in ('completion_tokens', 'tokens'):
                    cnt = _telemetry_non_neg_int(item.get(key))
                    if cnt is not None and cnt > 0:
                        tokens_per_second = round(cnt / seconds, 2)
                        break

        fallback_reason = (
            _telemetry_clean_text(item.get('fallback_reason'))
            or _telemetry_clean_text(item.get('move_override_reason'))
        )
        if not fallback_reason:
            override = item.get('move_override')
            if isinstance(override, str) and override.strip():
                fallback_reason = override.strip()
            elif override is True:
                fallback_reason = 'move_override'
        if not fallback_reason and item.get('arbiter_intervention') is True:
            sig = item.get('arbiter_signal')
            if isinstance(sig, dict):
                parts = [p for p in (_telemetry_clean_text(sig.get('type')), _telemetry_clean_text(sig.get('reason'))) if p]
                fallback_reason = 'arbiter: ' + ' — '.join(parts) if parts else 'interwencja sędziego'
            else:
                fallback_reason = 'interwencja sędziego'

        return {
            'ply': ply,
            'san': san,
            'uci': uci,
            'color': color,
            'model': model,
            'worker': worker,
            'seconds': round(seconds, 4) if seconds is not None else None,
            'response_ms': response_ms,
            'illegal_attempts': illegal_attempts,
            'total_attempts': total_attempts,
            'tokens_per_second': tokens_per_second,
            'fallback_reason': fallback_reason,
            'arbiter_intervention': bool(item.get('arbiter_intervention')),
            'model_proposed_uci': _telemetry_clean_text(item.get('model_proposed_uci')),
        }

    entries = []
    seen_plies = set()
    if isinstance(raw_moves, list) and raw_moves:
        for idx, move in enumerate(raw_moves):
            if not isinstance(move, dict):
                continue
            ply = move.get('ply') if type(move.get('ply')) is int and move.get('ply') >= 1 else idx + 1
            entry = normalize_entry(move, idx, inferred_color=('white' if ply % 2 == 1 else 'black') if pgn_sans else None)
            entries.append(entry)
            seen_plies.add(entry['ply'])
        for idx, san in enumerate(pgn_sans):
            ply = idx + 1
            if ply in seen_plies:
                continue
            entries.append(normalize_entry({'ply': ply, 'san': san}, idx, inferred_color='white' if ply % 2 == 1 else 'black'))
        entries.sort(key=lambda item: item['ply'])
        return entries

    count = max(len(pgn_sans), len(times))
    for idx in range(count):
        ply = idx + 1
        san = pgn_sans[idx] if idx < len(pgn_sans) else None
        entries.append(normalize_entry({'ply': ply, 'san': san}, idx, inferred_color='white' if ply % 2 == 1 else 'black'))
    return entries


def dispatch_panel_read(self, path, raw_path, user, *, DB, lock, state, get_live,
                        search_hf_models, _read_tournament_events, _event_journal,
                        tournament_preflight):
    """Called only after the browser session gate."""
    if path == '/api/remote-workers/metrics':
        try:
            self.send_json({'period': 'all', 'workers': remote_worker_metrics.WorkerMetrics(DB).summary()})
        except Exception:
            self.send_json({'error': 'Nie udało się odczytać statystyk agentów'}, 500)
        return
    if path == '/api/remote-workers/registry':
        try:
            self.send_json(registry_snapshot(DB, include_details=True))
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
        live_payload = dict(get_live())
        if 'move_telemetry' not in live_payload:
            live_payload['move_telemetry'] = _build_move_telemetry(
                live_payload.get('moves'),
                white_model=live_payload.get('white'),
                black_model=live_payload.get('black'),
                default_worker=live_payload.get('worker_id'),
            )
        self.send_json(live_payload)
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
            rows = c.execute('''SELECT id,started_at,white_model,black_model,result,pgn,move_count,
                    avg_move_seconds,adjudication_status,adjudication_json,inference_metadata_json,failure_reason,
                    failure_fen,failure_color,failure_side_to_move,failure_model_id
                    FROM games ORDER BY id DESC LIMIT 30''').fetchall()
        games = []
        for row in rows:
            item = dict(row, white=row['white_model'], black=row['black_model'],
                        moves=row['move_count'], avg_seconds=round(row['avg_move_seconds'],3))
            raw_pgn = item.pop('pgn', '') or ''
            try:
                move_metadata = json.loads(item.get('inference_metadata_json') or '[]')
            except (TypeError, json.JSONDecodeError):
                move_metadata = []
            item['arbiter_interventions'] = sum(
                1 for move in move_metadata
                if isinstance(move, dict) and move.get('arbiter_intervention')
            ) if isinstance(move_metadata, list) else 0
            item['pgn_url'] = f"/api/games/{row['id']}/pgn"
            item['lichess_url'] = tournament_statistics.build_lichess_analysis_url(
                raw_pgn, fen=item.get('failure_fen'))
            item.pop('inference_metadata_json', None)
            games.append(item)
        self.send_json(games)
    elif path.startswith('/api/games/') and path.endswith('/pgn'):
        try:
            game_id = int(path.split('/')[3])
            query = parse_query(urlsplit(raw_path).query)
            disposition = 'attachment' if query.get('download', [''])[0] in ('1', 'true', 'yes') else 'inline'
            with sqlite3.connect(DB) as c:
                c.row_factory = sqlite3.Row
                cols = _existing_game_columns(c, (
                    'id', 'started_at', 'ended_at', 'white_model', 'black_model', 'result', 'pgn',
                    'move_count', 'illegal_attempts', 'avg_move_seconds', 'tournament_id', 'pairing_id',
                    'adjudication_status', 'inference_metadata_json',
                ))
                row = c.execute(f"SELECT {','.join(cols)} FROM games WHERE id=?", (game_id,)).fetchone()
            if row is None:
                self.send_error(404, 'Nie znaleziono zapisanej partii')
            else:
                enriched = tournament_statistics.enrich_pgn_with_metadata(row['pgn'], dict(row))
                body = enriched.encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/x-chess-pgn; charset=utf-8')
                self.send_header('Content-Disposition', f'{disposition}; filename="game-{game_id}.pgn"')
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
                base_cols = [
                    'id', 'started_at', 'ended_at', 'white_model', 'black_model', 'result', 'pgn',
                    'move_count', 'illegal_attempts', 'avg_move_seconds', 'tournament_id', 'pairing_id',
                    'adjudication_status', 'adjudication_json', 'inference_metadata_json',
                    'failure_reason', 'failure_fen', 'failure_color', 'failure_side_to_move', 'failure_model_id',
                ]
                extra_cols = _existing_game_columns(c, ('move_times_json',))
                row = c.execute(f"SELECT {','.join(base_cols + extra_cols)} FROM games WHERE id=?", (game_id,)).fetchone()
            if row is None:
                self.send_json({'error': 'Nie znaleziono zapisanej partii'}, 404)
            else:
                payload = dict(row)
                try:
                    move_metadata = json.loads(payload.get('inference_metadata_json') or '[]')
                except (TypeError, json.JSONDecodeError):
                    move_metadata = []
                try:
                    move_times = json.loads(payload.get('move_times_json') or '[]')
                except (TypeError, json.JSONDecodeError):
                    move_times = []
                payload['arbiter_events'] = [
                    {'ply': item.get('ply'), 'color': item.get('color'),
                     'model': item.get('model'), 'signal': item.get('arbiter_signal'),
                     'response': item.get('arbiter_response'), 'response_seconds': item.get('seconds'),
                     'selected_move': item.get('uci')}
                    for item in move_metadata if isinstance(item, dict) and item.get('arbiter_intervention')
                ] if isinstance(move_metadata, list) else []
                payload['move_telemetry'] = _build_move_telemetry(
                    move_metadata if isinstance(move_metadata, list) else [],
                    pgn=payload.get('pgn'),
                    move_times=move_times if isinstance(move_times, list) else [],
                    white_model=payload.get('white_model'),
                    black_model=payload.get('black_model'),
                )
                payload['pgn_with_metadata'] = tournament_statistics.enrich_pgn_with_metadata(
                    payload.get('pgn'), payload, move_metadata=move_metadata if isinstance(move_metadata, list) else [])
                payload['pgn_url'] = f"/api/games/{game_id}/pgn"
                payload['lichess_url'] = tournament_statistics.build_lichess_analysis_url(
                    payload.get('pgn'), fen=payload.get('failure_fen'))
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
        query = parse_query(urlsplit(raw_path).query)
        with_metadata = query.get('metadata', [''])[0] in ('1', 'true', 'yes')
        with sqlite3.connect(DB) as c:
            c.row_factory = sqlite3.Row
            if with_metadata:
                cols = _existing_game_columns(c, (
                    'id', 'started_at', 'ended_at', 'white_model', 'black_model', 'result', 'pgn',
                    'move_count', 'illegal_attempts', 'avg_move_seconds', 'tournament_id', 'pairing_id',
                    'adjudication_status', 'inference_metadata_json',
                ))
                rows = c.execute(f"SELECT {','.join(cols)} FROM games ORDER BY id").fetchall()
                exported = [
                    tournament_statistics.enrich_pgn_with_metadata(row['pgn'], dict(row)).strip()
                    for row in rows if (row['pgn'] or '').strip()
                ]
            else:
                rows = c.execute('SELECT pgn FROM games ORDER BY id').fetchall()
                exported = [row['pgn'].strip() for row in rows if (row['pgn'] or '').strip()]
        body = ('\n\n'.join(exported) + ('\n' if exported else '')).encode('utf-8')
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
