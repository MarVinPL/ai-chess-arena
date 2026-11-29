import sqlite3
from unittest.mock import patch

from tournament_notifications import ensure_schema, mark_group_read, read_inbox


def event(event_id, stage, tournament=7, pairing=9, game=None):
    return {
        'id': event_id, 'at': '2026-11-29T01:00:00Z', 'stage': stage,
        'tournament_id': tournament, 'pairing_id': pairing, 'game_id': game,
        'worker_id': None, 'job_id': None, 'message': 'private',
    }


def test_receipts_are_per_user_durable_and_dont_mark_future_events(tmp_path):
    database = tmp_path / 'db.sqlite3'
    one = event('a', 'game_failed')
    two = event('b', 'game_failed')
    movement = event('c', 'move_played')
    with sqlite3.connect(database) as db:
        ensure_schema(db)
        inbox = read_inbox(db, 'operator', [two, two, movement, one])
        assert inbox['unread_groups'] == 1
        notice = inbox['notifications'][0]
        assert (notice['count'], notice['unread'], notice['severity']) == (2, 2, 'error')
        assert 'message' not in notice
        assert mark_group_read(db, 'operator', two['id'], [two, movement, one], 500)
        assert mark_group_read(db, 'operator', two['id'], [two, movement, one], 500)
    with sqlite3.connect(database) as db:
        assert read_inbox(db, 'operator', [two, movement, one])['unread_groups'] == 0
        assert read_inbox(db, 'other', [two, movement, one])['unread_groups'] == 1
        later = event('d', 'game_failed')
        assert not mark_group_read(db, 'operator', two['id'], [later, two, one], 500)
        after = read_inbox(db, 'operator', [later, two, one])
        assert (after['notifications'][0]['count'], after['notifications'][0]['unread']) == (3, 1)


def test_unrelated_games_and_missing_context_are_not_grouped():
    inputs = [event('a','game_finished',game=2),event('b','game_finished',game=3),
              event('c','blocked',None,None),event('d','blocked',None,None)]
    with sqlite3.connect(':memory:') as db:
        ensure_schema(db)
        assert read_inbox(db,'user',inputs)['unread_groups'] == 4
        with patch('tournament_notifications.time.time', return_value=100):
            assert mark_group_read(db,'user','a',inputs,7)
        with patch('tournament_notifications.time.time', return_value=108):
            assert read_inbox(db,'user',inputs[:1])['unread_groups'] == 1
            assert mark_group_read(db,'user','b',inputs,7)
            assert db.execute('SELECT COUNT(*) FROM tournament_notification_reads').fetchone()[0] == 1
