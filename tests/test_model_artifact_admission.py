"""Exact artifact authority uses one immutable decision for one version."""
import json
import sqlite3

import pytest

from model_allowlist import AllowlistError, resolve_admitted_artifact

REPO = 'owner/model'
REVISION = 'a' * 40
DIGEST = 'b' * 64
PATH = 'files/model.Q4_K_M.gguf'
SOURCE = f'https://huggingface.co/{REPO}'
URL = f'{SOURCE}/resolve/{REVISION}/{PATH}'
PIN = {'version_id': 1, 'source_path': PATH, 'sha256': DIGEST, 'size_bytes': 1024}
DECISION = {
    'model_id': 1, 'repo_id': REPO, 'revision': REVISION, 'status': 'eligible',
    'license': 'apache-2.0', 'admission_scope': ['PURE_AI'], 'artifact_pin': PIN,
}
METADATA = {'repo_id': REPO, 'revision': REVISION, 'source_path': PATH, 'download_url': URL}


@pytest.fixture
def db():
    with sqlite3.connect(':memory:') as connection:
        connection.executescript('''
            CREATE TABLE league_models(id INTEGER PRIMARY KEY,name TEXT,active INTEGER,format TEXT);
            CREATE TABLE model_versions(id INTEGER PRIMARY KEY,model_id INTEGER,license TEXT,
                license_verified INTEGER,filename TEXT,sha256 TEXT,size_bytes INTEGER,
                source TEXT,metadata_json TEXT);
            CREATE TABLE model_admission_decisions(model_id INTEGER PRIMARY KEY,status TEXT,
                repo_id TEXT,revision TEXT,snapshot_json TEXT);
            CREATE TABLE model_admission_history(id INTEGER PRIMARY KEY,model_id INTEGER,event TEXT,
                repo_id TEXT,revision TEXT,snapshot_json TEXT);
            INSERT INTO league_models VALUES(1,'Model',1,'PURE_AI');
        ''')
        connection.execute("INSERT INTO model_versions VALUES(1,1,'apache-2.0',1,'cache.gguf',?,1024,?,?)",
                           (DIGEST, SOURCE, json.dumps(METADATA)))
        snapshot = json.dumps(DECISION)
        connection.execute("INSERT INTO model_admission_decisions VALUES(1,'admitted',?,?,?)",
                           (REPO, REVISION, snapshot))
        connection.execute("INSERT INTO model_admission_history VALUES(9,1,'admitted',?,?,?)",
                           (REPO, REVISION, snapshot))
        connection.commit()
        yield connection


def resolve(db, version_id=1, scope='PURE_AI'):
    return resolve_admitted_artifact(db, model_id=1, version_id=version_id, scope=scope)


def test_exact_decision_is_read_only_and_returns_a_reservation_identity(db):
    db.execute('PRAGMA query_only=ON')
    before = db.total_changes
    assert resolve(db) == {
        **PIN, 'model_id': 1, 'decision_id': 9, 'repo_id': REPO, 'revision': REVISION,
        'license': 'apache-2.0', 'scope': 'PURE_AI',
    }
    assert db.total_changes == before


def test_newer_quantization_does_not_inherit_or_replace_admission(db):
    other_path = 'files/model.Q4_0.gguf'
    other_metadata = {**METADATA, 'source_path': other_path,
                      'download_url': f'{SOURCE}/resolve/{REVISION}/{other_path}'}
    db.execute("INSERT INTO model_versions VALUES(2,1,'apache-2.0',1,'new.gguf',?,2048,?,?)",
               ('c' * 64, SOURCE, json.dumps(other_metadata)))
    assert resolve(db)['version_id'] == 1
    with pytest.raises(AllowlistError):
        resolve(db, version_id=2)


@pytest.mark.parametrize(('column', 'value'), [
    ('sha256', 'c' * 64), ('size_bytes', 1025),
    ('license', 'mit'), ('license_verified', 0), ('source', 'https://example.org/weights'),
    ('metadata_json', json.dumps({**METADATA, 'source_path': 'files/other.gguf'})),
    ('metadata_json', json.dumps({**METADATA, 'download_url': URL + '?other=1'})),
    ('metadata_json', json.dumps({**METADATA, 'source_path': '../model.gguf'})),
    ('metadata_json', 'not JSON'),
])
def test_changed_version_identity_fails_closed(db, column, value):
    db.execute(f'UPDATE model_versions SET {column}=? WHERE id=1', (value,))
    with pytest.raises(AllowlistError):
        resolve(db)


def test_changing_local_cache_name_does_not_change_source_identity(db):
    db.execute("UPDATE model_versions SET filename='other-cache.gguf' WHERE id=1")
    assert resolve(db)['source_path'] == PATH


def test_legacy_and_unverified_decisions_cannot_mint_exact_snapshot(db):
    legacy = json.dumps({key: value for key, value in DECISION.items() if key != 'artifact_pin'})
    db.execute('UPDATE model_admission_history SET snapshot_json=?', (legacy,))
    with pytest.raises(AllowlistError):
        resolve(db)
    db.execute('UPDATE model_admission_decisions SET snapshot_json=?', (legacy,))
    with pytest.raises(AllowlistError):
        resolve(db)


def test_revocation_and_rollback_use_caller_transaction(db):
    db.execute('BEGIN IMMEDIATE')
    db.execute("UPDATE model_admission_decisions SET status='revoked'")
    db.execute("INSERT INTO model_admission_history VALUES(10,1,'revoked',?,?,?)",
               (REPO, REVISION, json.dumps(DECISION)))
    with pytest.raises(AllowlistError):
        resolve(db)
    db.rollback()
    assert resolve(db)['decision_id'] == 9


def test_decision_must_apply_in_requested_scope(db):
    with pytest.raises(AllowlistError):
        resolve(db, scope='OTHER')
