"""What a Viewer or an Operator receives from the shared panel reads (#692, B02/B04).

Pure functions, no I/O. The Admin response is untouched. For a Viewer every JSON
route has an explicit list of fields: a field that is not listed is dropped, and a
route without a list is refused, so new data stays hidden until somebody adds it
here. Dropped on purpose: Worker and job identifiers, file names, digests, paths,
memory and disk, licence evidence, raw model answers and exception texts.
"""
import re

from arena_auth import WebRole

HIDDEN_MESSAGE = 'Szczegóły widzi operator.'

# Stages whose message is a fixed text, a move, model names or a result. Every
# other stage may carry an exception text or a path, so its message is replaced.
_PLAIN_STAGES = frozenset((
    'idle', 'tournament_preflight', 'starting', 'pairing_select', 'waiting_for_phones',
    'game_prepare', 'game_resume_prepare', 'game_ready', 'game_running', 'game_resumed',
    'generating', 'move_played', 'game_finished', 'game_adjudicated', 'draft_champion',
    'passkey_prepare', 'passkey_question', 'passkey_generating', 'completed', 'stopped'))

_SCALARS = (str, int, float, bool, type(None))


def _pick(value, spec):
    """Copy only what ``spec`` names. None = a scalar; [spec] = a list; {} = a dict."""
    if spec is None:
        return value if isinstance(value, _SCALARS) else None
    if callable(spec):
        return spec(value)
    if isinstance(spec, list):
        return [_pick(item, spec[0]) for item in value] if isinstance(value, (list, tuple)) else []
    if not isinstance(value, dict):
        return None
    return {key: _pick(value[key], child) for key, child in spec.items() if key in value}


def _fields(names, **nested):
    return {**dict.fromkeys(names.split()), **nested}


def _constant(replacement):
    return lambda _value: replacement


def _with_message(spec):
    def project(value):
        item = _pick(value, spec)
        if item is not None and 'message' in item and item.get('stage') not in _PLAIN_STAGES:
            item['message'] = HIDDEN_MESSAGE
        return item
    return project


_MOVE = _fields('ply color by model san uci piece seconds fen arbiter_intervention')
_TELEMETRY = _fields('ply san uci color model seconds response_ms illegal_attempts total_attempts '
                     'tokens_per_second arbiter_intervention')
_LIVE = _with_message(_fields(
    'stage message model color fen updated_at stage_started_at generation_started_at tournament_id '
    'pairing_id pairing_stage game_id white black proposed_move elapsed_seconds result game_state '
    'execution_phase variant question_no champion move_count adjudication_status stop_requested executor',
    legal_moves=[None], moves=[_MOVE], last_move=_MOVE, move_telemetry=[_TELEMETRY],
    events=[_with_message(_fields('at stage message model color tournament_id pairing_id game_id result'))]))
_STATE = _fields(
    'fen turn game_over result termination running illegal_attempts avg_move_seconds games_saved '
    'tournament_running llm_online',
    moves=[_MOVE], last_move=_MOVE, live=_LIVE,
    models=_constant([]), active_model=_constant(None), memory_mb=_constant({}),
    error=lambda value: HIDDEN_MESSAGE if value else '',
    tournament_error=lambda value: HIDDEN_MESSAGE if value else value)
_GAME = _fields(
    'id started_at ended_at white_model black_model white black result move_count moves avg_move_seconds '
    'avg_seconds illegal_attempts tournament_id pairing_id adjudication_status arbiter_interventions '
    'pgn_url lichess_url')
_GAME_DETAIL = {**_GAME, 'pgn': None, 'pgn_with_metadata': None, 'move_telemetry': [_TELEMETRY]}
_EVENT = _fields('id at stage tournament_id pairing_id game_id')
_INBOX = _fields('unread_groups more', notifications=[_fields(
    'id at severity title view tournament_id pairing_id count unread')])
_MODEL = _fields('id name format active version_id status license license_verified')
_RATING = _fields('name elo elo_change wins draws losses games score win_rate')
_TOURNAMENTS = _fields(
    'id name format status created_at games_planned draft_games_played_or_planned completed_games players '
    'qualification_percent resume_blocked initial_entrant_count late_admission_limit late_admission_used '
    'parent_tournament_id admission_batch_id has_checkpoint total_games_planned')
_FIXTURE = _fields(
    'id stage round_no match_no leg status white_model_id black_model_id winner_model_id game_id '
    'white_name black_name white_seed black_seed saved_game_id result ended_at move_count '
    'adjudication_status game_url')
_SEED = _fields('model_id seed name')
_QUEUE_MODEL = _fields('cache download_on_demand', blockers=_constant([]))
_VIEW = {
    'tournament': _fields('id name format status created_at qualification_percent initial_entrant_count '
                          'late_admission_limit late_admission_used parent_tournament_id admission_batch_id '
                          'rules_version'),
    'standings': [_fields('model_id name played points wins draws losses')],
    'fixtures': [_FIXTURE], 'roster_counts': _fields('eliminated remaining total'),
    'dispatch_queue': _fields(
        'tournament_id observed_at state worker_eligibility',
        blocker=lambda value: HIDDEN_MESSAGE if value else None,
        pairings=[_fields('pairing_id position stage status source executor white_name black_name',
                          white_model=_QUEUE_MODEL, black_model=_QUEUE_MODEL)]),
    'bracket': [_fields('round_no', matches=[_FIXTURE], byes=[_SEED])], 'seeds': [_SEED],
    'champion': _fields('winner_model_id name'), 'bracket_status': None, 'active_pairing': _FIXTURE,
    'live': _LIVE, 'progress': {key: _fields('completed planned') for key in ('league', 'draft', 'total')},
    'late_admission': _fields(
        'initial_entrant_count limit used remaining',
        batches=[_fields('id qualification_tournament_id available_slots status created_at completed_at '
                         'qualification_status')],
        results=[_fields('model_id name rank points wins draws outcome decided_at')],
        candidates=_constant([])),
    'eta': _fields('state reason lower_seconds upper_seconds computed_at method quality',
                   sample_counts=_fields('league draft'), remaining=_fields('league draft')),
}
_SUMMARY = _fields('samples mean median')
_PLAYER = _fields('model_id name wins draws losses failed adjudicated move_count illegal_attempts '
                  'total_attempts win_rate avg_move_seconds illegal_move_rate')
_STATISTICS = {
    'tournament_id': None, 'stage': None, 'calendar_game_seconds': _SUMMARY,
    'players': [{**_PLAYER, 'configurations': [_fields(
        'version_id max_tokens thinking temperature', move_seconds=_SUMMARY,
        effective_tokens_per_second=_SUMMARY)]}],
    'head_to_head': {'models': [_PLAYER], 'matrix': [_fields('model_id name', cells=[_fields(
        'opponent_id opponent_name wins draws losses failed played')])]},
}

_VIEWER = (
    (r'/api/state', _STATE),
    (r'/api/live', _LIVE),
    (r'/api/tournament-notifications', _INBOX),
    (r'/api/tournament-events', _fields('next_before', events=[_EVENT])),
    (r'/api/games', [_GAME]),
    (r'/api/games/[A-Za-z0-9._-]{1,128}', _GAME_DETAIL),
    (r'/api/models', [_MODEL]),
    (r'/api/league(?:/engine)?', [_RATING]),
    (r'/api/tournaments', [_TOURNAMENTS]),
    (r'/api/tournaments/[1-9][0-9]{0,17}/view', _VIEW),
    (r'/api/tournaments/[1-9][0-9]{0,17}/statistics', _STATISTICS),
)
_VIEWER = tuple((re.compile(pattern), spec) for pattern, spec in _VIEWER)

# An Operator sees the decision, not its evidence, and never the owner's buttons.
_ADMISSION = [_fields(
    'model_id repo_id revision status license technical_readiness eligible display_name block_reason',
    admission_scope=[None], restrictions=[None], technical_blockers=[None], blockers=[None],
    decision=_fields('status decided_at'), history=_constant([]),
    can_restore=_constant(False), can_admit=_constant(False), can_revoke=_constant(False))]


class ProjectionRefused(LookupError):
    """This role has no approved form of the route's response."""


def project(role, path, payload):
    """The part of ``payload`` that ``role`` may see on a successful GET ``path``."""
    if role is WebRole.ADMIN:
        return payload
    if role is WebRole.OPERATOR:
        return _pick(payload, _ADMISSION) if path == '/api/model-admission' else payload
    for pattern, spec in _VIEWER:
        if pattern.fullmatch(path):
            return _pick(payload, spec)
    raise ProjectionRefused(path)


def viewer_move_metadata(moves):
    """Move metadata for the PGN file: times and retries, no Worker or runtime."""
    hidden = {'worker_id', 'worker_name', 'worker', 'runtime', 'engine'}
    return [{key: value for key, value in move.items() if key not in hidden}
            for move in moves if isinstance(move, dict)] if isinstance(moves, list) else []


class RoleView:
    """The request handler as the read dispatcher sees it, with projected JSON.

    Everything except send_json goes to the real handler. A projection that is
    missing or fails closes the response instead of sending the full data.
    """

    def __init__(self, handler, role, path):
        self._handler, self._role, self._path = handler, role, path

    def __getattr__(self, name):
        return getattr(self._handler, name)

    def send_json(self, payload, code=200, extra_headers=()):
        if code != 200:
            # A Viewer gets the status; error texts may quote paths or SQL.
            if self._role is WebRole.VIEWER:
                payload = {'error': 'Nie udało się odczytać danych.'}
        else:
            try:
                payload = project(self._role, self._path, payload)
            except ProjectionRefused:
                payload, code = {'error': 'Brak uprawnień'}, 403
        self._handler.send_json(payload, code, extra_headers)
