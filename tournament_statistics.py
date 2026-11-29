"""Read historical tournament measurements without modifying the rankings."""
from datetime import datetime
import json
import math
from statistics import mean, median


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
    try:
        moves = json.loads(row['inference_metadata_json'])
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
                    'losses': 0, 'failed': 0, 'adjudicated': 0, 'configs': {}}
        for row in db.execute("""
            SELECT m.id,m.name FROM tournament_entries e JOIN league_models m ON m.id=e.model_id
            WHERE e.tournament_id=? ORDER BY m.name COLLATE NOCASE,m.id
        """, (tournament_id,))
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
        for model_id, win in ((white, '1-0'), (black, '0-1')):
            player = players.get(model_id)
            if player is None:
                continue
            result = game['result']
            outcome = ('failed' if not completed else 'wins' if result == win else
                       'draws' if result == '1/2-1/2' else 'losses')
            player[outcome] += 1
            if completed and adjudicated:
                player['adjudicated'] += 1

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
            group = player['configs'].setdefault(_configuration(move), {'times': [], 'rates': []})
            group['times'].append(seconds)
            rate = _effective_tokens(move, seconds)
            if rate is not None and _number(rate):
                group['rates'].append(rate)
    for player in players.values():
        completed = player['wins'] + player['draws'] + player['losses']
        player['win_rate'] = round(player['wins'] / completed, 4) if completed else None
        player['configurations'] = [
            {'version_id': key[0], 'max_tokens': key[1], 'thinking': key[2], 'temperature': key[3],
             'move_seconds': _summary(group['times']), 'effective_tokens_per_second': _summary(group['rates'])}
            for key, group in player.pop('configs').items()
        ]
    return {
        'tournament_id': tournament_id, 'stage': stage, 'players': list(players.values()),
        'calendar_game_seconds': _summary(durations),
    }
