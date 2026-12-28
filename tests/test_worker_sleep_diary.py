"""#1083: evidence about a sleeping phone, collected without any test session."""
import json
from pathlib import Path
import re
import sqlite3

import pytest

import remote_worker_sleep_diary as diary
from remote_worker_commands import WorkerCommands
from remote_worker_tokens import WorkerTokenStore
from scripts import sleep_report
from worker_telemetry import WorkerTelemetryStore

ROOT = Path(__file__).resolve().parents[1]
ME = 'phone_me_123456'
NOW = 1_800_000_000.0


class Clock:
    now = NOW

    def __call__(self):
        return self.now


@pytest.fixture
def arena(tmp_path):
    path, clock = tmp_path / 'arena.sqlite', Clock()
    token = WorkerTokenStore(path, clock=clock).issue(ME)
    return path, clock, token


def line(at, kind='tick', **fields):
    return {'at': at, 'kind': kind, 'doze': False, 'light': None, 'screen': False, 'power': False,
            'exempt': True, 'saver': False, 'battery': 50, **fields}


def rows(path, source='phone'):
    with sqlite3.connect(path) as db:
        return [(at, kind, json.loads(entry)) for at, kind, entry in db.execute(
            'SELECT at_ms,kind,entry FROM worker_sleep_diary WHERE source=? ORDER BY at_ms', (source,))]


def consent(path, clock, token, **fields):
    store = WorkerTelemetryStore(path, clock=clock)
    store.ensure_schema()
    return store.set_consent(ME, token, **fields)


def test_arena_keeps_each_silence_and_marks_its_own_restart(arena, monkeypatch):
    path, clock, token = arena
    commands = WorkerCommands(path, clock=clock)
    monkeypatch.setattr(diary, '_STARTED', NOW + 100)

    def poll(after, allowed=True):
        clock.now += after
        commands.poll(ME, allowed, machine_token=token)

    poll(0)
    poll(120)  # the Arena started 100 s in
    poll(29)   # an ordinary hand-over to the native part
    poll(600)
    poll(8, allowed=False)
    poll(5000)  # switched off on purpose, no silence
    assert [entry for _at, _kind, entry in rows(path, 'arena')] == [
        {'ms': 120_000, 'arena_restarted': True}, {'ms': 600_000, 'arena_restarted': False}]


def test_phone_lines_need_consent_are_kept_once_and_leave_with_a_purge(arena):
    path, clock, token = arena
    store = diary.WorkerSleepDiary(path, clock=clock)
    at = int(NOW * 1000)
    batch = [line(at, 'doze_on', doze=True), line(at + 1, 'gap', ms=60_000, asleep_ms=0, failed=2)]
    assert store.record(ME, batch, machine_token=token) == {'state': 'disabled'}
    epoch = consent(path, clock, token, enabled=True)['consent_epoch']
    # A line with an impossible time does not hold up the others.
    for _ in range(2):
        assert store.record(ME, [*batch, line(1)], machine_token=token) == {'state': 'recorded'}
    assert [kind for _at, kind, _entry in rows(path)] == ['doze_on', 'gap']
    with pytest.raises(PermissionError):
        store.record(ME, batch, machine_token='x' * 43)
    consent(path, clock, token, enabled=False, expected_epoch=epoch, purge=True)
    assert rows(path) == []


@pytest.mark.parametrize('bad', [
    [], [line(1)] * 9, ['x'], [line(1, 'other')], [line(1, position='e4')], [line(1, doze=1)],
    [line(1, battery=101)], [line(True)], [line(1, 'gap')], [line(1, 'gap', ms=-1, asleep_ms=0, failed=0)],
])
def test_other_content_is_refused(arena, bad):
    path, clock, token = arena
    with pytest.raises(ValueError):
        diary.WorkerSleepDiary(path, clock=clock).record(ME, bad, machine_token=token)


def test_old_and_excess_rows_go(arena, monkeypatch):
    path, clock, token = arena
    consent(path, clock, token, enabled=True)
    monkeypatch.setattr(diary, 'KEEP_ROWS', 3)
    store = diary.WorkerSleepDiary(path, clock=clock)
    at = int(NOW * 1000)
    store.record(ME, [line(at + n) for n in range(5)], machine_token=token)
    assert [row[0] for row in rows(path)] == [at + 2, at + 3, at + 4]
    monkeypatch.setattr(diary, 'KEEP_SECONDS', 3600)
    clock.now += 3601
    store.record(ME, [line(int(clock.now * 1000))], machine_token=token)
    assert len(rows(path)) == 1


def phone(*events):
    """(minute, kind, fields) -> rows as read from the database."""
    return [(minute * 60_000, kind, line(0, kind, **fields)) for minute, kind, fields in events]


def test_verdict_needs_deep_doze_and_names_the_cause():
    dozing = {'doze': True}
    base = [(0, 'on', {}), (30, 'doze_on', dozing)]
    assert sleep_report.diagnose([], [], [])['verdict'] == 'no_diary'
    assert sleep_report.diagnose(phone((0, 'on', {}), (5, 'tick', {})), [], [])['verdict'] == 'no_doze'
    assert sleep_report.diagnose(phone(*base, (31, 'doze_off', {})), [], [])['verdict'] == 'doze_too_short'
    good = sleep_report.diagnose(
        phone(*base, (35, 'tick', dozing), (40, 'doze_off', {})), [], [10 * 60_000, 36 * 60_000])
    assert (good['verdict'], good['contacts_in_doze'], good['moves_in_doze']) == ('doze_ok', 1, 1)

    gap = {'ms': 20 * 60_000, 'asleep_ms': 0, 'failed': 0}
    for fields, expected in (({'asleep_ms': 19 * 60_000}, 'cpu'), ({'failed': 4}, 'network'), ({}, 'frozen')):
        found = sleep_report.diagnose(
            phone(*base, (51, 'doze_off', {}), (52, 'gap', {**gap, **fields})), [], [])
        assert (found['verdict'], found['doze_gaps'][0][2]) == ('doze_silences', expected)

    # The same silence seen by the Arena is not listed twice, its restart not at all.
    arena_rows = [(at * 60_000, 'gap', {'ms': 60_000, 'arena_restarted': restarted})
                  for at, restarted in ((52, False), (90, False), (95, True))]
    found = sleep_report.diagnose(phone(*base, (51, 'doze_off', {}), (52, 'gap', gap)), arena_rows, [])
    assert found['arena_only'] == [(89 * 60_000, 90 * 60_000)]


def test_report_reads_the_database(arena, capsys, monkeypatch):
    path, clock, token = arena
    consent(path, clock, token, enabled=True)
    at = int(NOW * 1000)
    diary.WorkerSleepDiary(path, clock=clock).record(
        ME, [line(at, 'doze_on', doze=True), line(at + 60_000, doze=True)], machine_token=token)
    monkeypatch.setattr(sleep_report.time, 'time', lambda: NOW + 100)
    assert sleep_report.main(['--db', str(path), '--events']) == 0
    assert sleep_report.VERDICTS['doze_ok'] in capsys.readouterr().out


def test_app_and_arena_agree_on_the_lines():
    kotlin = (ROOT / 'remote_worker_gui/android/WorkerSleepDiary.kt').read_text(encoding='utf-8')
    rust = (ROOT / 'remote_worker_gui/src-tauri/src/android_sleep_diary.rs').read_text(encoding='utf-8')
    fields = set(re.findall(r'\.put\("(\w+)"', kotlin))
    assert fields == {'at', 'kind', 'light', 'battery', *diary._FLAGS}
    sent = set(re.findall(r'"((?:on|off|doze_\w+|light_\w+|screen_\w+|power_\w+))"', kotlin))
    assert sent | {'tick', 'gap', 'step'} == diary.PHONE_KINDS
    for kind, extra in diary._EXTRA.items():
        assert f'"{kind}"' in rust and all(f'"{name}":' in rust for name in extra)
    assert f'const BATCH: i32 = {diary.MAX_ENTRIES};' in rust
    background = (ROOT / 'remote_worker_gui/android/WorkerBackground.kt').read_text(encoding='utf-8')
    assert 'WorkerSleepDiary.start(this)' in background and 'WorkerSleepDiary.stop(this)' in background
