"""Models on phones (#1043): what may be removed, and fetching what a tournament needs.

A GGUF on a phone is *unused* when no planned, running, stopped or failed
tournament has it, it is not the model this phone chose last and it is not the
Qwen4 pack. The panel offers to remove those files.

With ``ARENA_WORKER_MODEL_SYNC=1`` a tournament that waits for a phone also
prepares one: ``stop`` → ``download`` (selects a cached file too) → ``start``,
one closed panel command at a time, each only after the phone reported the
previous one. When the phone reports no space, one unused file is removed first.
The phone keeps every check it had: its panel switch, Wi-Fi only, no removal of
a loaded model. Nothing is sent to a phone that computes, that a person
stopped from the panel, or whose llama.cpp is switched off: it cannot play a
GGUF, and the engine is the choice of the person at the phone (#1112).
"""
from contextlib import closing
import json
import os
import sqlite3
import time

ENV = 'ARENA_WORKER_MODEL_SYNC'
ACTOR = 'sync'
# The same value as android_nord_pack::PANEL_DIGEST: the whole Qwen4 pack.
NORD_PACK = '73a5284f34e6f3babcb0217f98207ec32ed93526c421a05b30faeeadb5cb20ef'
KEPT_STATUSES = ('planned', 'running', 'stopped', 'failed')
RECENT_SECONDS = 86400
READY_SECONDS = 30
# How long one step counts as the previous step of the next one.
STEP_SECONDS = 600
# After ``start`` the phone needs a moment to load the model and report ready.
READY_WAIT_SECONDS = 180
RETRY_SECONDS = 300
MAX_DOWNLOADS_PER_HOUR = 3
_NO_SPACE = ('insufficient_storage', 'za mało miejsca')


def enabled(environ=os.environ):
    return environ.get(ENV) == '1'


def _tables(db):
    return {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def used_digests(db):
    if not {'tournaments', 'tournament_entries', 'model_versions'} <= _tables(db):
        return set()
    marks = ','.join('?' * len(KEPT_STATUSES))
    return {row[0] for row in db.execute(
        'SELECT v.sha256 FROM tournament_entries e JOIN model_versions v ON v.id=e.version_id '
        f'JOIN tournaments t ON t.id=e.tournament_id WHERE t.status IN ({marks}) AND v.sha256 IS NOT NULL',
        KEPT_STATUSES)}


def _chosen(db):
    """worker_id -> (SHA-256, checked_at) of the model the phone reported ready last."""
    if 'worker_inference_capabilities' not in _tables(db):
        return {}
    return {row[0]: (row[1], row[2]) for row in db.execute(
        'SELECT worker_id,model_sha256,checked_at FROM worker_inference_capabilities')}


def reported_llama(db):
    """worker_id -> the llama.cpp switch, for apps that report it."""
    if 'worker_phone_engines' not in _tables(db):
        return {}
    return {row[0]: row[1] == 1 for row in db.execute('SELECT worker_id,llama_enabled FROM worker_phone_engines')}


def _llama_off(db):
    """Phones that cannot play a GGUF now. An app that does not report the switch
    is judged by its last readiness: it offers nord only with llama.cpp off."""
    reported = reported_llama(db)
    off = {worker_id for worker_id, on in reported.items() if not on}
    if 'engine_id' in {row[1] for row in db.execute('PRAGMA table_info(worker_inference_capabilities)')}:
        off |= {row[0] for row in db.execute(
            "SELECT worker_id FROM worker_inference_capabilities WHERE engine_id='nord'")} - set(reported)
    return off


def unused(db, worker_id, cached):
    """The cached digests of one phone that nothing needs, in the phone's order."""
    keep = used_digests(db) | {NORD_PACK}
    chosen = _chosen(db).get(worker_id)
    if chosen:
        keep.add(chosen[0])
    return [digest for digest in cached if digest not in keep]


def prepare(path, digests, *, keep=(), clock=time.time, notify=None):
    """One step towards a ready phone for each model in ``digests``.

    A phone that chose a model in ``keep`` (the opponent's) is not given another one.
    Called again and again while a tournament waits. Returns the ids of the
    commands it queued.
    """
    import worker_command_admin
    if not enabled() or not worker_command_admin.enabled():
        return []
    from remote_worker_commands import CommandRefused, WorkerCommands
    if notify is None:
        from worker_push import notify_in_background as notify
    commands = WorkerCommands(path, clock=clock)
    now = clock()
    with closing(sqlite3.connect(path, timeout=10)) as db:
        planned = _plan(db, list(dict.fromkeys(d for d in digests if d)), now, keep)
    sent = []
    for worker_id, kind, extra in planned:
        try:
            command = commands.send(worker_id, kind, actor=ACTOR, **extra)
        except CommandRefused:
            continue  # switched off on the phone, or another command waits
        notify(commands, command['command_id'])
        sent.append(command['command_id'])
    return sent


def _plan(db, digests, now, keep=()):
    """Read only: [(worker_id, kind, command arguments)]."""
    from remote_worker_resource_reservations import admitted_native_models
    catalog = {model['sha256']: model for model in admitted_native_models(db)}
    chosen = _chosen(db)
    ready = {sha for sha, at in chosen.values() if at > now - READY_SECONDS}
    missing = [d for d in digests if d not in ready and d in catalog]
    if not missing:
        return []
    llama_off = _llama_off(db)
    phones = {}
    for worker_id, models in db.execute(
            'SELECT c.worker_id,m.models FROM worker_remote_control c JOIN worker_phone_models m '
            'ON m.worker_id=c.worker_id WHERE c.allowed=1 AND c.seen_at>? ORDER BY c.worker_id',
            (now - RECENT_SECONDS,)):
        if (worker_id not in llama_off and not _computing(db, worker_id, now)
                and not _stopped_by_person(db, worker_id)):
            phones[worker_id] = json.loads(models)

    # One phone per model. A phone already busy with a needed model keeps it;
    # a phone that chose one of the other needed models is left alone.
    assigned = {}
    for digest in missing:
        model = catalog[digest]
        free = [w for w in phones if w not in assigned]
        working = [w for w in free if _last_download(db, w, now) == (model['model_id'], model['version_id'])]
        holders = [w for w in free if chosen.get(w, (None,))[0] == digest]
        spare = [w for w in free if chosen.get(w, (None,))[0] not in {*digests, *keep}]
        cached = [w for w in spare if digest in phones[w]]
        for worker_id in (working or holders or cached or spare)[:1]:
            assigned[worker_id] = digest

    planned = []
    for worker_id, digest in assigned.items():
        step = _step(db, worker_id, phones[worker_id], catalog, digest, now)
        if step:
            planned.append((worker_id, *step))
    return planned


def _computing(db, worker_id, now):
    if 'worker_job_safety' not in _tables(db):
        return False
    return db.execute("SELECT 1 FROM worker_job_safety WHERE worker_id=? AND state='running' AND deadline>?",
                      (worker_id, now)).fetchone() is not None


def _stopped_by_person(db, worker_id):
    row = db.execute("SELECT kind,actor FROM worker_remote_commands WHERE worker_id=? "
                     "AND kind IN ('start','stop') ORDER BY seq DESC LIMIT 1", (worker_id,)).fetchone()
    return bool(row) and row[0] == 'stop' and row[1] != ACTOR


def _last_download(db, worker_id, now):
    """(model_id, version_id) this module asked the phone for a moment ago."""
    row = db.execute("SELECT model_id,version_id FROM worker_remote_commands WHERE worker_id=? AND actor=? "
                     "AND kind='download' AND created_at>? ORDER BY seq DESC LIMIT 1",
                     (worker_id, ACTOR, now - STEP_SECONDS)).fetchone()
    return tuple(row) if row else None


def _step(db, worker_id, cached, catalog, digest, now):
    """The next command for this phone and model, or None to wait."""
    model = catalog[digest]
    download = ('download', {'model_id': model['model_id'], 'version_id': model['version_id']})
    last = db.execute(
        'SELECT kind,state,reason,detail,created_at,expires_at,delivered_at,finished_at,model_id,version_id '
        'FROM worker_remote_commands WHERE worker_id=? AND actor=? ORDER BY seq DESC LIMIT 1',
        (worker_id, ACTOR)).fetchone()
    attempts = db.execute(
        "SELECT COUNT(*) FROM worker_remote_commands WHERE worker_id=? AND actor=? AND kind='download' "
        'AND model_id=? AND version_id=? AND created_at>?',
        (worker_id, ACTOR, model['model_id'], model['version_id'], now - 3600)).fetchone()[0]
    kind, state, reason, detail, created, expires, delivered, finished, model_id, version_id = last or (None,) * 10
    if state == 'queued' and expires > now:
        return None
    if state == 'delivered':
        from remote_worker_commands import _report_seconds
        if delivered > now - _report_seconds(kind):
            return None
    same = (model_id, version_id) == (model['model_id'], model['version_id'])
    fresh = finished is not None and finished > now - STEP_SECONDS
    exhausted = attempts >= MAX_DOWNLOADS_PER_HOUR
    if state == 'refused' and reason == 'stopped_on_phone':
        return None if finished > now - 3600 else ('stop', {})
    if state == 'refused' and reason == 'no_wifi' and finished > now - RETRY_SECONDS:
        return None
    if (kind == 'download' and state == 'refused' and fresh
            and any(word in (detail or '') for word in _NO_SPACE)):
        sizes = {sha: item['size_bytes'] for sha, item in catalog.items()}
        removable = unused(db, worker_id, cached)
        if not removable or exhausted:
            return None
        return 'remove', {'sha256': max(removable, key=lambda sha: sizes.get(sha, float('inf')))}
    if exhausted and not (kind == 'download' and state == 'done' and same):
        return None
    if state == 'done' and fresh:
        if kind in ('stop', 'remove'):
            return download
        if kind == 'download' and same:
            return 'start', {}
        if kind == 'start' and finished > now - READY_WAIT_SECONDS:
            return None
    return 'stop', {}
