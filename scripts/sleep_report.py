#!/usr/bin/env python3
"""Diagnosis of a sleeping phone from the diary (#1083). Reads only.

  sleep_report.py --db PATH [--hours 24] [--worker WORKER_ID] [--events]

Times are printed in Polish local time. Run on the Arena host.
"""
import argparse
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import sqlite3
import sys
import time
from zoneinfo import ZoneInfo

WARSAW = ZoneInfo('Europe/Warsaw')
CAUSES = {
    'cpu': 'procesor spał (Android pominął blokadę uśpienia)',
    'network': 'brak sieci (telefon próbował się połączyć)',
    'frozen': 'system zamroził aplikację (procesor pracował, prób nie było)',
}


def cause(entry):
    """Why the phone was silent, from its own two clocks and failed polls."""
    if entry['asleep_ms'] * 2 >= entry['ms']:
        return 'cpu'
    return 'network' if entry['failed'] else 'frozen'


def periods(rows, field):
    """[(start, end)] when a state flag was on; a row holds until the next one."""
    found, start = [], None
    for at, _kind, entry in rows:
        if entry[field] and start is None:
            start = at
        elif not entry[field] and start is not None:
            found.append((start, at))
            start = None
    if start is not None:
        found.append((start, rows[-1][0]))
    return found


def overlap(spans, start, end):
    return sum(max(0, min(end, b) - max(start, a)) for a, b in spans)


def diagnose(phone, arena, moves):
    """Facts and one verdict for one Worker; every time in milliseconds."""
    doze = periods(phone, 'doze')
    in_doze = [(at, kind, entry) for at, kind, entry in phone if entry['doze']]
    gaps = [(at - entry['ms'], at, cause(entry)) for at, kind, entry in phone if kind == 'gap']
    doze_gaps = [gap for gap in gaps if overlap(doze, gap[0], gap[1]) > 0]
    result = {
        'doze': doze, 'light': periods(phone, 'light'), 'gaps': gaps, 'doze_gaps': doze_gaps,
        'contacts_in_doze': sum(kind == 'tick' for _at, kind, _entry in in_doze),
        'moves_in_doze': sum(any(a <= at <= b for a, b in doze) for at in moves),
        'not_exempt': any(not entry['exempt'] for _at, _kind, entry in in_doze),
        # The phone cannot report these: seen only by the Arena.
        'arena_only': [(at - entry['ms'], at) for at, _kind, entry in arena
                       if not entry['arena_restarted'] and not any(a < at and b > at - entry['ms'] for a, b, _ in gaps)],
    }
    if not phone:
        verdict = 'no_diary'
    elif not doze:
        verdict = 'no_doze'
    elif doze_gaps:
        verdict = 'doze_silences'
    elif result['contacts_in_doze']:
        verdict = 'doze_ok'
    else:
        verdict = 'doze_too_short'
    return {**result, 'verdict': verdict}


VERDICTS = {
    'no_diary': 'Telefon nie przysłał dziennika (stara aplikacja, wyłączone „Działaj w tle” albo udostępnianie).',
    'no_doze': 'Głębokie uśpienie nie wystąpiło, więc nic jeszcze nie rozstrzyga.',
    'doze_silences': 'W głębokim uśpieniu były przerwy w kontakcie. Przyczyny niżej.',
    'doze_ok': 'Worker odpowiadał w głębokim uśpieniu bez przerw.',
    'doze_too_short': 'Głębokie uśpienie było za krótkie, żeby coś rozstrzygnąć.',
}


def read(db_path, since_ms, worker=None):
    with closing(sqlite3.connect(f'{Path(db_path).resolve().as_uri()}?mode=ro', uri=True)) as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'worker_sleep_diary' not in tables:
            return {}
        workers = [row[0] for row in db.execute(
            'SELECT DISTINCT worker_id FROM worker_sleep_diary WHERE at_ms>=? ORDER BY 1', (since_ms,))]
        labels = (dict(db.execute('SELECT worker_id,label FROM worker_labels'))
                  if 'worker_labels' in tables else {})
        found = {}
        for one in workers:
            if worker not in (None, one):
                continue
            rows = {'phone': [], 'arena': []}
            for source, at, kind, entry in db.execute(
                    'SELECT source,at_ms,kind,entry FROM worker_sleep_diary WHERE worker_id=? AND at_ms>=? '
                    'ORDER BY at_ms', (one, since_ms)):
                rows[source].append((at, kind, json.loads(entry)))
            moves = [int(row[0] * 1000) for row in db.execute(
                'SELECT created_at FROM worker_result_journal WHERE worker_id=? AND created_at>=?',
                (one, since_ms / 1000))] if 'worker_result_journal' in tables else []
            found[one] = {'label': labels.get(one), **rows, 'moves': moves}
        return found


def clock(ms):
    return datetime.fromtimestamp(ms / 1000, WARSAW).strftime('%d.%m %H:%M:%S')


def span(start, end):
    return f'{clock(start)} – {clock(end)} ({(end - start) / 60000:.1f} min)'


def render(worker, data, events=False):
    facts = diagnose(data['phone'], data['arena'], data['moves'])
    lines = [f"== {data['label'] or worker} ({worker})", VERDICTS[facts['verdict']]]
    lines += [f'  głębokie uśpienie: {span(*period)}' for period in facts['doze']]
    lines.append(f"  lekkie uśpienie: {len(facts['light'])} razy; w głębokim: "
                 f"{facts['contacts_in_doze']} potwierdzeń kontaktu, {facts['moves_in_doze']} ruchów")
    if facts['not_exempt']:
        lines.append('  UWAGA: aplikacja nie była zwolniona z optymalizacji baterii.')
    lines += [f"  przerwa{' w głębokim uśpieniu' if gap in facts['doze_gaps'] else ''}: "
              f'{span(gap[0], gap[1])}, {CAUSES[gap[2]]}' for gap in facts['gaps']]
    lines += [f'  przerwa widoczna tylko w Arenie: {span(*gap)}' for gap in facts['arena_only']]
    if events:
        lines += [f'  {clock(at)} {kind} {json.dumps(entry, sort_keys=True)}' for at, kind, entry in data['phone']]
    return '\n'.join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--db', required=True)
    parser.add_argument('--hours', type=float, default=24)
    parser.add_argument('--worker')
    parser.add_argument('--events', action='store_true', help='print every phone line too')
    args = parser.parse_args(argv)
    if not Path(args.db).is_file():
        parser.error('database not found')
    found = read(args.db, int((time.time() - args.hours * 3600) * 1000), args.worker)
    if not found:
        print('Brak wpisów w dzienniku uśpienia.')
    for worker, data in found.items():
        print(render(worker, data, args.events))
    return 0


if __name__ == '__main__':
    sys.exit(main())
