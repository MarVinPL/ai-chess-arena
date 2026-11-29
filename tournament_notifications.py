"""Panel notification metadata and per-user read receipts."""
from collections import OrderedDict
import time

IMPORTANT_STAGES = {
    'completed': ('info', 'Turniej zakończony', 'tournaments'),
    'game_finished': ('info', 'Partia zakończona', 'history'),
    'game_adjudicated': ('warning', 'Wynik partii rozstrzygnięty przez sędziego', 'tournaments'),
    'game_failed': ('error', 'Nie udało się zakończyć partii', 'tournaments'),
    'blocked': ('warning', 'Wykonanie turnieju zablokowane', 'tournaments'),
    'error': ('error', 'Błąd wykonania turnieju', 'tournaments'),
    'model_watchdog_restart': ('warning', 'Ponowne uruchomienie silnika', 'models'),
    'model_watchdog_error': ('error', 'Błąd silnika modelu', 'models'),
}


def ensure_schema(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS tournament_notification_reads (
            username TEXT NOT NULL, event_id TEXT NOT NULL, expires_at INTEGER NOT NULL,
            PRIMARY KEY (username, event_id)
        )
    """)
    db.execute("""
        CREATE INDEX IF NOT EXISTS tournament_notification_reads_expiry
        ON tournament_notification_reads(expires_at)
    """)


def _groups(events):
    groups = OrderedDict()
    seen = set()
    for event in events:
        stage = event['stage']
        if stage not in IMPORTANT_STAGES or event['id'] in seen:
            continue
        seen.add(event['id'])
        key = (stage, event['tournament_id'], event['pairing_id'], event['game_id'],
               event['worker_id'], event['job_id'])
        # With no attributable context the underlying events may be unrelated.
        if all(value is None for value in key[1:]):
            key += (event['id'],)
        groups.setdefault(key, []).append(event)
    return list(groups.values())


def read_inbox(db, username, events):
    read = {row[0] for row in db.execute("""
        SELECT event_id FROM tournament_notification_reads WHERE username=? AND expires_at>?
    """, (username, int(time.time())))}
    inbox = []
    for group in _groups(events):
        event = group[0]
        severity, title, view = IMPORTANT_STAGES[event['stage']]
        unread = sum(item['id'] not in read for item in group)
        inbox.append({
            'id': event['id'], 'at': event['at'], 'severity': severity, 'title': title, 'view': view,
            'tournament_id': event['tournament_id'], 'pairing_id': event['pairing_id'],
            'count': len(group), 'unread': unread,
        })
    visible = inbox[:100]
    return {
        'notifications': visible, 'unread_groups': sum(item['unread'] > 0 for item in inbox),
        'more': len(inbox) > len(visible),
    }


def mark_group_read(db, username, event_id, events, retention_seconds):
    group = next((item for item in _groups(events) if item[0]['id'] == event_id), None)
    if group is None:
        return False
    now = int(time.time())
    db.execute('DELETE FROM tournament_notification_reads WHERE expires_at<=?', (now,))
    db.executemany("""
        INSERT OR IGNORE INTO tournament_notification_reads(username,event_id,expires_at) VALUES(?,?,?)
    """, [(username, item['id'], now + retention_seconds) for item in group])
    return True
