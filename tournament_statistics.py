"""Read-only tournament performance statistics, H2H matrix, and PGN export helpers."""
from datetime import datetime
import json
import math
import re
from statistics import mean, median
from urllib.parse import quote


def _number(value):
    if type(value) not in (int, float) or value < 0:
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _summary(values):
    return {
        'samples': len(values),
        'mean': round(mean(values), 4) if values else None,
        'median': round(median(values), 4) if values else None,
    }


def _duration(row):
    try:
        started = datetime.fromisoformat(row['started_at'])
        ended = datetime.fromisoformat(row['ended_at'])
        seconds = (ended - started).total_seconds()
        if started.tzinfo is not None and ended.tzinfo is not None and seconds > 0:
            return seconds
    except (TypeError, ValueError):
        pass
    return None


def _linked_games(db, tournament_id, stage):
    # Match the strict pairing/tournament/result linkage in tournament standings.
    return db.execute("""
        SELECT p.id AS pairing_id,p.white_model_id,p.black_model_id,p.status,
               g.result,g.started_at,g.ended_at,g.adjudication_status,
               g.inference_metadata_json
        FROM tournament_pairings p
        JOIN games g ON g.id=p.game_id AND g.tournament_id=p.tournament_id AND g.pairing_id=p.id
        WHERE p.tournament_id=? AND p.stage=?
        AND ((p.status='completed' AND g.result IN ('1-0','0-1','1/2-1/2'))
              OR p.status='failed')
        ORDER BY g.ended_at,p.id
    """, (tournament_id, stage))



def calendar_duration_samples(db, tournament_id, stage, observed_at):
    """Completed samples from the same tournament/phase, known by the cutoff."""
    samples = []
    for row in _linked_games(db, tournament_id, stage):
        if (row['white_model_id'] == row['black_model_id'] or row['status'] != 'completed'
                or row['adjudication_status'] == 'adjudicated'):
            continue
        seconds = _duration(row)
        if seconds is not None and datetime.fromisoformat(row['ended_at']).timestamp() <= observed_at:
            samples.append(seconds)
    return samples

def _decoded_moves(row):
    raw = row['inference_metadata_json'] if isinstance(row, dict) or hasattr(row, 'keys') else row
    try:
        moves = json.loads(raw)
        if isinstance(moves, list):
            return moves
    except (TypeError, ValueError, RecursionError):
        pass
    return []


def _configuration(move):
    options = move.get('inference')
    options = options if isinstance(options, dict) else {}
    version = move.get('model_version_id')
    maximum = options.get('max_tokens')
    thinking = options.get('thinking')
    temperature = options.get('temperature')
    return (
        version if type(version) is int and version > 0 else None,
        maximum if type(maximum) is int and maximum > 0 else None,
        thinking if type(thinking) is bool else None,
        temperature if _number(temperature) else None,
    )


def _move_attempt_counts(move):
    """Return (illegal_attempts, total_attempts) for a single recorded move."""
    observations = move.get('budget_observations')
    if isinstance(observations, list) and observations:
        valid_obs = [obs for obs in observations if isinstance(obs, dict)]
        if valid_obs:
            illegal = sum(1 for obs in valid_obs if obs.get('valid_move') is False)
            return illegal, len(valid_obs)
    raw_illegal = move.get('illegal_attempts')
    if type(raw_illegal) is int and raw_illegal >= 0:
        return raw_illegal, 1 + raw_illegal
    raw_retries = move.get('retries')
    if type(raw_retries) is int and raw_retries >= 0:
        return raw_retries, 1 + raw_retries
    return 0, 1


def _effective_tokens(move, seconds):
    # The recorded time includes the complete move operation and any retry.
    observations = move.get('budget_observations')
    if not seconds or move.get('arbiter_intervention') or not isinstance(observations, list) or not observations:
        return None
    tokens = []
    for attempt, observation in enumerate(observations, 1):
        if not isinstance(observation, dict) or observation.get('attempt') != attempt:
            return None
        count = observation.get('completion_tokens')
        if type(count) is not int or not _number(count):
            return None
        tokens.append(count)
    if observations[-1].get('valid_move') is True and _number(sum(tokens)):
        return sum(tokens) / seconds
    return None


def read_statistics(db, tournament_id, stage):
    if stage not in ('league', 'draft'):
        raise ValueError('Nieobsługiwana faza turnieju.')
    if not db.execute('SELECT 1 FROM tournaments WHERE id=?', (tournament_id,)).fetchone():
        raise KeyError('Nie znaleziono turnieju.')
    players = {
        row['id']: {'model_id': row['id'], 'name': row['name'], 'wins': 0, 'draws': 0,
                    'losses': 0, 'failed': 0, 'adjudicated': 0,
                    'move_count': 0, 'illegal_attempts': 0, 'total_attempts': 0,
                    'move_times': [], 'configs': {}}
        for row in db.execute("""
            SELECT m.id,m.name FROM tournament_entries e JOIN league_models m ON m.id=e.model_id
            WHERE e.tournament_id=? ORDER BY m.name COLLATE NOCASE,m.id
        """, (tournament_id,))
    }
    h2h = {
        row_id: {
            col_id: {'wins': 0, 'draws': 0, 'losses': 0, 'failed': 0}
            for col_id in players if col_id != row_id
        }
        for row_id in players
    }
    durations = []
    for game in _linked_games(db, tournament_id, stage):
        white, black = game['white_model_id'], game['black_model_id']
        if white == black:
            continue
        completed = game['status'] == 'completed'
        adjudicated = game['adjudication_status'] == 'adjudicated'
        seconds = _duration(game)
        if completed and not adjudicated and seconds is not None:
            durations.append(seconds)
        result = game['result']
        for model_id, win in ((white, '1-0'), (black, '0-1')):
            player = players.get(model_id)
            if player is None:
                continue
            outcome = ('failed' if not completed else 'wins' if result == win else
                       'draws' if result == '1/2-1/2' else 'losses')
            player[outcome] += 1
            if completed and adjudicated:
                player['adjudicated'] += 1

        if white in h2h and black in h2h[white]:
            if not completed:
                h2h[white][black]['failed'] += 1
                h2h[black][white]['failed'] += 1
            elif result == '1-0':
                h2h[white][black]['wins'] += 1
                h2h[black][white]['losses'] += 1
            elif result == '0-1':
                h2h[white][black]['losses'] += 1
                h2h[black][white]['wins'] += 1
            elif result == '1/2-1/2':
                h2h[white][black]['draws'] += 1
                h2h[black][white]['draws'] += 1

        counted_plies = set()
        for move in _decoded_moves(game):
            if not isinstance(move, dict):
                continue
            color = move.get('color')
            model_id = white if color == 'white' else black if color == 'black' else None
            player = players.get(model_id)
            seconds = move.get('seconds')
            ply = move.get('ply')
            if (player is None or move.get('model_id') != model_id or not _number(seconds)
                    or type(ply) is not int or ply < 1 or ply in counted_plies):
                continue
            counted_plies.add(ply)
            player['move_times'].append(seconds)
            player['move_count'] += 1
            illegal, attempts = _move_attempt_counts(move)
            player['illegal_attempts'] += illegal
            player['total_attempts'] += attempts
            group = player['configs'].setdefault(_configuration(move), {'times': [], 'rates': []})
            group['times'].append(seconds)
            rate = _effective_tokens(move, seconds)
            if rate is not None and _number(rate):
                group['rates'].append(rate)
    for player in players.values():
        completed = player['wins'] + player['draws'] + player['losses']
        player['win_rate'] = round(player['wins'] / completed, 4) if completed else None
        all_times = player.pop('move_times')
        player['avg_move_seconds'] = round(mean(all_times), 4) if all_times else None
        total_attempts = player['total_attempts']
        player['illegal_move_rate'] = (
            round(player['illegal_attempts'] / total_attempts, 4) if total_attempts > 0 else None
        )
        player['configurations'] = [
            {'version_id': key[0], 'max_tokens': key[1], 'thinking': key[2], 'temperature': key[3],
             'move_seconds': _summary(group['times']), 'effective_tokens_per_second': _summary(group['rates'])}
            for key, group in player.pop('configs').items()
        ]
    player_list = list(players.values())
    head_to_head = {
        'models': [
            {
                'model_id': p['model_id'],
                'name': p['name'],
                'wins': p['wins'],
                'draws': p['draws'],
                'losses': p['losses'],
                'failed': p['failed'],
                'move_count': p['move_count'],
                'illegal_attempts': p['illegal_attempts'],
                'total_attempts': p['total_attempts'],
                'illegal_move_rate': p['illegal_move_rate'],
                'avg_move_seconds': p['avg_move_seconds'],
            }
            for p in player_list
        ],
        'matrix': [
            {
                'model_id': row_p['model_id'],
                'name': row_p['name'],
                'cells': [
                    None if col_p['model_id'] == row_p['model_id'] else {
                        'opponent_id': col_p['model_id'],
                        'opponent_name': col_p['name'],
                        **h2h[row_p['model_id']][col_p['model_id']],
                        'played': (
                            h2h[row_p['model_id']][col_p['model_id']]['wins']
                            + h2h[row_p['model_id']][col_p['model_id']]['draws']
                            + h2h[row_p['model_id']][col_p['model_id']]['losses']
                        ),
                    }
                    for col_p in player_list
                ],
            }
            for row_p in player_list
        ],
    }
    return {
        'tournament_id': tournament_id, 'stage': stage, 'players': player_list,
        'calendar_game_seconds': _summary(durations),
        'head_to_head': head_to_head,
    }


_PGN_TAG_RE = re.compile(r'^\[([A-Za-z0-9_]+)\s+"((?:\\.|[^"\\])*)"\]\s*$')
_PGN_MOVE_NUM_RE = re.compile(r'^\d+\.(?:\.\.)?$')
_PGN_RESULT_TOKENS = frozenset({'1-0', '0-1', '1/2-1/2', '*'})


def _pgn_escape_header(value):
    text = str(value).replace('\r', ' ').replace('\n', ' ').strip()
    return text.replace('\\', '\\\\').replace('"', '\\"')


def _pgn_sanitize_comment(value):
    return str(value).replace('{', '(').replace('}', ')').replace('\r', ' ').replace('\n', ' ').strip()


def _split_pgn_headers_and_body(pgn_text):
    headers = []
    body_lines = []
    in_headers = True
    for line in (pgn_text or '').splitlines():
        stripped = line.strip()
        if in_headers:
            match = _PGN_TAG_RE.match(stripped)
            if match:
                headers.append((match.group(1), match.group(2)))
                continue
            if stripped == '' and headers:
                in_headers = False
                continue
            if stripped == '':
                continue
            in_headers = False
        body_lines.append(line)
    body = '\n'.join(body_lines).strip()
    return headers, body


def _annotate_movetext(body, move_metadata):
    if not body or not move_metadata:
        return body
    by_ply = {}
    for idx, move in enumerate(move_metadata, 1):
        if not isinstance(move, dict):
            continue
        ply = move.get('ply') if type(move.get('ply')) is int and move.get('ply') >= 1 else idx
        if ply in by_ply:
            continue
        parts = []
        seconds = move.get('seconds')
        if _number(seconds):
            parts.append(f'{seconds:.2f}s')
        illegal, _ = _move_attempt_counts(move)
        if illegal > 0:
            parts.append(f'retries={illegal}')
        worker = move.get('worker_id') or move.get('worker_name') or move.get('worker')
        if worker:
            parts.append(f'worker={_pgn_sanitize_comment(worker)}')
        if move.get('arbiter_intervention'):
            parts.append('arbiter=1')
        if parts:
            by_ply[ply] = '{ ' + ', '.join(parts) + ' }'
    if not by_ply:
        return body
    # Tokenize while preserving existing { ... } comments intact.
    tokens = re.findall(r'\{[^}]*\}|\S+', body)
    out = []
    ply = 0
    for i, token in enumerate(tokens):
        out.append(token)
        if token.startswith('{') or _PGN_MOVE_NUM_RE.match(token) or token in _PGN_RESULT_TOKENS:
            continue
        ply += 1
        comment = by_ply.get(ply)
        next_is_comment = (i + 1 < len(tokens) and tokens[i + 1].startswith('{'))
        if comment and not next_is_comment:
            out.append(comment)
    return ' '.join(out)


def enrich_pgn_with_metadata(pgn_text, game_row=None, move_metadata=None):
    """Return PGN enriched with AI metadata headers and per-move timing/retry comments."""
    raw = (pgn_text or '').strip()
    row = dict(game_row) if game_row is not None else {}
    if move_metadata is None:
        move_metadata = _decoded_moves(row.get('inference_metadata_json'))
    elif not isinstance(move_metadata, list):
        move_metadata = []

    headers, body = _split_pgn_headers_and_body(raw)
    existing_keys = {k for k, _ in headers}

    def add_header(key, value):
        if key in existing_keys or value is None:
            return
        text = str(value).strip()
        if not text:
            return
        headers.append((key, _pgn_escape_header(text)))
        existing_keys.add(key)

    white_model = row.get('white_model')
    black_model = row.get('black_model')
    add_header('White', white_model)
    add_header('Black', black_model)
    if row.get('result'):
        add_header('Result', row['result'])

    started_at = row.get('started_at')
    if isinstance(started_at, str) and started_at:
        try:
            dt = datetime.fromisoformat(started_at.replace('Z', '+00:00'))
            add_header('UTCDate', dt.strftime('%Y.%m.%d'))
            add_header('UTCTime', dt.strftime('%H:%M:%S'))
        except ValueError:
            pass

    add_header('GameId', row.get('id'))
    add_header('TournamentId', row.get('tournament_id'))
    add_header('WhiteModel', white_model)
    add_header('BlackModel', black_model)

    side_times = {'white': [], 'black': []}
    side_illegal = {'white': 0, 'black': 0}
    side_workers = {'white': [], 'black': []}
    side_runtimes = {'white': [], 'black': []}
    total_illegal_from_moves = 0
    seen_plies = set()

    for move in move_metadata:
        if not isinstance(move, dict):
            continue
        ply = move.get('ply')
        if type(ply) is int and ply >= 1:
            if ply in seen_plies:
                continue
            seen_plies.add(ply)
        color = move.get('color')
        if color not in ('white', 'black'):
            continue
        seconds = move.get('seconds')
        if _number(seconds):
            side_times[color].append(seconds)
        illegal, _ = _move_attempt_counts(move)
        side_illegal[color] += illegal
        total_illegal_from_moves += illegal
        worker = move.get('worker_id') or move.get('worker_name') or move.get('worker')
        if worker and str(worker) not in side_workers[color]:
            side_workers[color].append(str(worker))
        runtime = move.get('runtime') or move.get('engine')
        if runtime and str(runtime) not in side_runtimes[color]:
            side_runtimes[color].append(str(runtime))

    if side_workers['white']:
        add_header('WhiteWorker', ', '.join(side_workers['white']))
    if side_workers['black']:
        add_header('BlackWorker', ', '.join(side_workers['black']))
    if side_runtimes['white']:
        add_header('WhiteRuntime', ', '.join(side_runtimes['white']))
    if side_runtimes['black']:
        add_header('BlackRuntime', ', '.join(side_runtimes['black']))
    if side_times['white']:
        add_header('WhiteAvgMoveSeconds', f'{mean(side_times["white"]):.3f}')
    if side_times['black']:
        add_header('BlackAvgMoveSeconds', f'{mean(side_times["black"]):.3f}')
    if move_metadata:
        add_header('WhiteIllegalAttempts', side_illegal['white'])
        add_header('BlackIllegalAttempts', side_illegal['black'])

    if _number(row.get('avg_move_seconds')):
        add_header('AvgMoveSeconds', f'{float(row["avg_move_seconds"]):.3f}')

    row_illegal = row.get('illegal_attempts')
    if move_metadata:
        add_header('IllegalAttempts', max(total_illegal_from_moves, row_illegal if type(row_illegal) is int and row_illegal >= 0 else 0))
    elif type(row_illegal) is int and row_illegal >= 0:
        add_header('IllegalAttempts', row_illegal)

    adj = row.get('adjudication_status')
    if adj and adj != 'not_applicable':
        add_header('AdjudicationStatus', adj)

    annotated_body = _annotate_movetext(body, move_metadata)
    header_block = '\n'.join(f'[{k} "{v}"]' for k, v in headers)
    if header_block and annotated_body:
        return f'{header_block}\n\n{annotated_body}\n'
    if header_block:
        return f'{header_block}\n'
    return f'{annotated_body}\n' if annotated_body else ''


def build_lichess_analysis_url(pgn_text, *, fen=None):
    """Build a Lichess analysis board URL from PGN movetext (or FEN fallback)."""
    _, body = _split_pgn_headers_and_body(pgn_text or '')
    clean_moves = re.sub(r'\{[^}]*\}', ' ', body)
    clean_moves = ' '.join(clean_moves.split())
    if clean_moves:
        encoded = quote(clean_moves, safe='')
        if len(encoded) <= 1800:
            return f'https://lichess.org/analysis/pgn/{encoded}'
    if isinstance(fen, str) and fen.strip():
        fen_slug = quote('_'.join(fen.strip().split()), safe='_/')
        return f'https://lichess.org/analysis/standard/{fen_slug}'
    return 'https://lichess.org/paste'
