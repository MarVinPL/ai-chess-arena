import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import server


def event(value, age=0):
    stamp = datetime.now(timezone.utc) - timedelta(seconds=age)
    return {'at': stamp.strftime('%Y-%m-%dT%H:%M:%SZ'), 'message': value}


def test_live_reads_do_not_prune_history(tmp_path):
    for persisted, visible in ((500, 40), (200, 1)):
        path = tmp_path / f'{persisted}.jsonl'
        entries = [event(index) for index in range(persisted)]
        before = b''.join(json.dumps(item).encode() + b'\n' for item in entries)
        path.write_bytes(before)
        assert server._read_jsonl(path, visible, 3600) == entries[-visible:]
        assert path.read_bytes() == before


def test_log_limits_apply_on_append_without_losing_recent_good_entries(tmp_path, monkeypatch):
    path = tmp_path / 'events.jsonl'
    monkeypatch.setattr(server, 'LOG_MAX_BYTES', 256)
    minimum = event('kept')
    latest = event('latest')
    path.write_bytes(b'x' * 400 + b'\n[]\n' + json.dumps(event('expired', 7200)).encode() +
                     b'\n\xff\n' + json.dumps(minimum).encode() + b'\n')
    assert server._read_jsonl(path, 10, 3600) == [minimum]
    server._append_jsonl(path, latest, 5, 3600)
    assert server._read_jsonl(path, 10, 3600) == [minimum, latest]
    previous = path.read_bytes()
    server._append_jsonl(path, event('x' * 1000), 5, 3600)
    assert path.read_bytes() == previous
    server._append_jsonl(path, event('x' * 100), 2, 3600)
    assert path.stat().st_size <= 256
    assert len(server._read_jsonl(path, 10, 3600)) == 2


def test_independent_writes_and_reads_publish_complete_logs(tmp_path):
    path = tmp_path / 'events.jsonl'
    def append_and_read(value):
        server._append_jsonl(path, event(value), 50, 3600)
        assert server._read_jsonl(path, 1, 3600)

    with ThreadPoolExecutor(max_workers=8) as executor:
        list(executor.map(append_and_read, range(50)))
    assert {item['message'] for item in server._read_jsonl(path, 100, 3600)} == set(range(50))
    assert not path.with_suffix('.jsonl.tmp').exists()


def journal_entry(tournament_id, stage='move_played', age=0):
    return dict(event('private generator output', age), stage=stage, tournament_id=tournament_id,
                pairing_id=3, worker_id='worker-test', response='private generator output')


def test_event_journal_filters_pages_and_keeps_same_second_retries(tmp_path, monkeypatch):
    path = tmp_path / 'events.jsonl'
    monkeypatch.setattr(server, 'LIVE_EVENTS_LOG', path)
    first = journal_entry(7, 'retrying', age=30)
    second = dict(first)
    latest = dict(journal_entry(7, age=10), event_id='d' * 32)
    other = journal_entry(8)
    for item in (first, second, latest, other):
        server._append_jsonl(path, item, 500, 3600)

    page = server._event_journal('tournament_id=7&pairing_id=3&limit=2')
    assert [entry['stage'] for entry in page['events']] == ['move_played', 'retrying']
    assert page['events'][0]['id'] == 'd' * 32
    assert page['events'][0]['worker_id'] == 'worker-test'
    assert 'private generator output' not in json.dumps(page)
    cursor = page['next_before']
    server._append_jsonl(path, dict(journal_entry(7), event_id='e' * 32), 500, 3600)
    older = server._event_journal('tournament_id=7&pairing_id=3&before=' + cursor)
    assert [entry['stage'] for entry in older['events']] == ['retrying']
    assert older['events'][0]['id'] != cursor
    assert older['next_before'] is None
    assert server._event_journal('before=' + 'f' * 32) is None
    assert len(server._event_journal('stage=retrying')['events']) == 2
