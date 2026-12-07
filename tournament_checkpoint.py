"""Integrity-checked, transactional checkpoints for resumable tournaments."""
from __future__ import annotations
from contextlib import closing

import hashlib
import json
import sqlite3
import time
from pathlib import Path

SCHEMA_VERSION = 1


def ensure_schema(db_path: str | Path) -> None:
    with closing(sqlite3.connect(db_path, timeout=10)) as db, db:
        db.execute('''CREATE TABLE IF NOT EXISTS tournament_checkpoints (
            tournament_id INTEGER PRIMARY KEY,
            schema_version INTEGER NOT NULL,
            payload_json TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY(tournament_id) REFERENCES tournaments(id) ON DELETE CASCADE
        )''')


def _canonical(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True,
                      separators=(',', ':'), allow_nan=False)


def save(db_path: str | Path, tournament_id: int, payload: dict) -> dict:
    if not isinstance(payload, dict) or payload.get('tournament_id') != int(tournament_id):
        raise ValueError('Checkpoint nie zawiera zgodnego identyfikatora turnieju')
    if payload.get('schema_version') != SCHEMA_VERSION:
        raise ValueError('Nieobsługiwana wersja checkpointu')
    encoded = _canonical(payload)
    digest = hashlib.sha256(encoded.encode('utf-8')).hexdigest()
    stamp = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
    # SQLite transaction is atomic; synchronous=FULL requests durable commit.
    with closing(sqlite3.connect(db_path, timeout=10, isolation_level='IMMEDIATE')) as db, db:
        db.execute('PRAGMA synchronous=FULL')
        db.execute('''INSERT INTO tournament_checkpoints
            (tournament_id,schema_version,payload_json,sha256,updated_at)
            VALUES(?,?,?,?,?) ON CONFLICT(tournament_id) DO UPDATE SET
            schema_version=excluded.schema_version,payload_json=excluded.payload_json,
            sha256=excluded.sha256,updated_at=excluded.updated_at''',
            (int(tournament_id), SCHEMA_VERSION, encoded, digest, stamp))
        row = db.execute('SELECT schema_version,payload_json,sha256 FROM tournament_checkpoints WHERE tournament_id=?',
                         (int(tournament_id),)).fetchone()
        if not row or row[0] != SCHEMA_VERSION or row[1] != encoded or row[2] != digest:
            raise RuntimeError('Nie udało się potwierdzić trwałego zapisu checkpointu')
        if hashlib.sha256(row[1].encode('utf-8')).hexdigest() != row[2]:
            raise RuntimeError('Kontrola integralności checkpointu nie powiodła się')
    return {'tournament_id': int(tournament_id), 'sha256': digest, 'updated_at': stamp}


def load(db_path: str | Path, tournament_id: int) -> dict | None:
    with closing(sqlite3.connect(db_path, timeout=10)) as db, db:
        return load_from_connection(db, tournament_id)


def load_from_connection(db: sqlite3.Connection, tournament_id: int) -> dict | None:
    """Verify the checkpoint visible in the caller's read snapshot."""
    row = db.execute('SELECT schema_version,payload_json,sha256 FROM tournament_checkpoints WHERE tournament_id=?',
                     (int(tournament_id),)).fetchone()
    if row is None:
        return None
    version, encoded, digest = row
    if version != SCHEMA_VERSION:
        raise ValueError('Checkpoint ma nieobsługiwaną wersję; wznowienie zablokowane')
    actual = hashlib.sha256(encoded.encode('utf-8')).hexdigest()
    if actual != digest:
        raise ValueError('Checkpoint jest uszkodzony; wznowienie zablokowane')
    try:
        payload = json.loads(encoded)
    except json.JSONDecodeError as exc:
        raise ValueError('Checkpoint zawiera niepoprawny JSON; wznowienie zablokowane') from exc
    if not isinstance(payload, dict) or payload.get('tournament_id') != int(tournament_id):
        raise ValueError('Checkpoint ma niezgodny identyfikator turnieju')
    return payload


def delete(db_path: str | Path, tournament_id: int) -> None:
    with closing(sqlite3.connect(db_path, timeout=10)) as db, db:
        db.execute('DELETE FROM tournament_checkpoints WHERE tournament_id=?', (int(tournament_id),))


def save_in_transaction(
    db: sqlite3.Connection, tournament_id: int, payload: dict,
    *, expected_sha256: str,
) -> dict:
    """CAS checkpoint within the caller-owned transaction.

    The Arena coordinator must commit this change in the SAME transaction
    as the validated phone result and the lease release. This method never
    opens or commits its own transaction and never changes the phone's state.
    """
    if not isinstance(db, sqlite3.Connection) or not db.in_transaction:
        raise ValueError("Caller-owned SQLite transaction is required")
    if type(tournament_id) is not int or tournament_id <= 0:
        raise ValueError("Invalid tournament ID")
    if not isinstance(payload, dict) or (
        type(payload.get("tournament_id")) is not int
        or payload["tournament_id"] != tournament_id
        or payload.get("schema_version") != SCHEMA_VERSION
    ):
        raise ValueError("Invalid checkpoint payload")
    if not isinstance(expected_sha256, str) or (
        len(expected_sha256) != 64
        or any(ch not in "0123456789abcdef" for ch in expected_sha256)
    ):
        raise ValueError("Invalid expected checkpoint hash")
    row = db.execute(
        "SELECT schema_version,sha256,payload_json FROM tournament_checkpoints "
        "WHERE tournament_id=?", (tournament_id,)
    ).fetchone()
    if not row or row[0] != SCHEMA_VERSION or row[1] != expected_sha256 or (
        hashlib.sha256(row[2].encode("utf-8")).hexdigest() != row[1]
    ):
        raise ValueError("Checkpoint changed or corrupted; remote result rejected")
    encoded = _canonical(payload)
    digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    updated = db.execute(
        "UPDATE tournament_checkpoints SET "
        "schema_version=?,payload_json=?,sha256=?,updated_at=? "
        "WHERE tournament_id=? AND sha256=?",
        (SCHEMA_VERSION, encoded, digest, stamp, tournament_id, expected_sha256)
    )
    if updated.rowcount != 1:
        raise ValueError("Checkpoint concurrently modified")
    return {"tournament_id": tournament_id, "sha256": digest,
            "updated_at": stamp}
