import json
import sqlite3
from urllib.parse import quote

import pytest

import league
from model_allowlist import AllowlistError, OWNER_ADMISSION_KEY, resolve_admitted_artifact
from model_manifest import load_manifest
from scripts.plan_exact_model_admissions import apply_plan, run


@pytest.fixture
def historical_db(tmp_path, monkeypatch):
    path = tmp_path / 'historical.sqlite3'
    monkeypatch.setattr(league, 'DB', path)
    league.init()
    with sqlite3.connect(path) as db:
        for item in load_manifest()['models']:
            mid = item['model_id']
            repo, revision, source_path = (item[key] for key in ('repo_id', 'revision', 'source_path'))
            source = f'https://huggingface.co/{repo}'
            meta = {'repo_id': repo, 'revision': revision, 'source_path': source_path,
                    'download_url': f'{source}/resolve/{revision}/{quote(source_path, safe="/")}'}
            decision = {'model_id': mid, 'repo_id': repo, 'revision': revision,
                        'status': 'eligible', 'license': item['license'], 'admission_scope': ['PURE_AI']}
            db.execute("INSERT INTO league_models(id,name,created_at) VALUES (?,?,'test')", (mid, repo))
            db.execute("""INSERT INTO model_versions
                (id,model_id,version_key,filename,sha256,size_bytes,source,license,
                 license_verified,metadata_json,created_at)
                VALUES (?,?,'pinned','cached.gguf',?,?,?,?,1,?,'test')""",
                (mid, mid, item['sha256'], item['size_bytes'], source, item['license'], json.dumps(meta)))
            db.execute("""INSERT INTO model_admission_decisions
                (model_id,status,actor,decided_at,repo_id,revision,snapshot_json)
                VALUES(?,'admitted','arena','test',?,?,?)""",
                (mid, repo, revision, json.dumps({**decision, 'owner_admission': OWNER_ADMISSION_KEY})))
            db.execute("""INSERT INTO model_admission_history
                (model_id,event,actor,occurred_at,repo_id,revision,snapshot_json)
                VALUES(?,'admitted','arena','test',?,?,?)""",
                (mid, repo, revision, json.dumps(decision)))
    return path


def test_plan_preserves_database_and_excludes_age_gated_model(historical_db):
    before = historical_db.read_bytes()
    first = run(historical_db)
    assert not first['apply']
    assert {row['model_id'] for row in first['models'] if row['status'] == 'proposed'} == {1, 2, 3, 4, 5, 7, 8}
    assert first['models'][5]['status'] == 'withheld'
    assert run(historical_db) == first
    assert historical_db.read_bytes() == before


def test_newer_catalogued_version_does_not_replace_historical_evidence(historical_db):
    with sqlite3.connect(historical_db) as db:
        db.execute("""INSERT INTO model_versions
            (model_id,version_key,sha256,size_bytes,source,license,license_verified,metadata_json,created_at)
            SELECT model_id,'other-quant',?,size_bytes,source,license,1,metadata_json,'test'
            FROM model_versions WHERE id=1""", ('0' * 64,))
    first = run(historical_db)['models'][0]
    assert first['status'] == 'proposed'
    assert first['artifact_pin']['version_id'] == 1


@pytest.mark.parametrize('reason', ['ambiguous', 'revoked', 'unverified', 'foreign_scope', 'missing_history'])
def test_uncertain_evidence_is_blocked(historical_db, reason):
    with sqlite3.connect(historical_db) as db:
        if reason == 'ambiguous':
            db.execute("""INSERT INTO model_versions
                (model_id,version_key,sha256,size_bytes,source,license,license_verified,metadata_json,created_at)
                SELECT model_id,'duplicate',sha256,size_bytes,source,license,1,metadata_json,'test'
                FROM model_versions WHERE id=1""")
        elif reason == 'revoked':
            db.execute("UPDATE model_admission_decisions SET status='revoked' WHERE model_id=1")
        elif reason == 'unverified':
            db.execute('UPDATE model_versions SET license_verified=0 WHERE id=1')
        elif reason == 'foreign_scope':
            db.execute("""UPDATE model_admission_history SET snapshot_json=
                json_set(snapshot_json,'$.admission_scope',json('["OTHER"]')) WHERE model_id=1""")
        else:
            db.execute('DELETE FROM model_admission_history WHERE model_id=1')
    assert run(historical_db)['models'][0]['status'] == 'blocked'


def test_migration_appends_exact_decisions_and_is_idempotent(historical_db):
    with sqlite3.connect(historical_db) as db:
        db.execute("UPDATE model_versions SET metadata_json=json_remove(metadata_json,'$.source_path') WHERE id=3")
    initial = run(historical_db)
    assert initial['models'][2]['fill_source_path'] is True
    with sqlite3.connect(historical_db) as db:
        db.execute('BEGIN IMMEDIATE')
        history = db.execute('SELECT * FROM model_admission_history ORDER BY id').fetchall()
        changed = apply_plan(db, initial, load_manifest())
        assert changed == [1, 2, 3, 4, 5, 7, 8]
        assert db.execute('SELECT * FROM model_admission_history WHERE id<=8 ORDER BY id').fetchall() == history
        approved = resolve_admitted_artifact(db, model_id=1, version_id=1, scope='PURE_AI')
        assert approved['decision_id'] > 8
        restored = resolve_admitted_artifact(db, model_id=3, version_id=3, scope='PURE_AI')
        assert restored['source_path'] == initial['models'][2]['artifact_pin']['source_path']
        assert db.execute('SELECT COUNT(*) FROM model_admission_decisions').fetchone() == (8,)
        assert db.execute('SELECT COUNT(*) FROM model_versions').fetchone() == (8,)
    reviewed = run(historical_db)
    with sqlite3.connect(historical_db) as db:
        db.execute('BEGIN IMMEDIATE')
        assert apply_plan(db, reviewed, load_manifest()) == []


@pytest.mark.parametrize('change', [
    "json_set(metadata_json,'$.source_path','other.gguf')",
    "json_set(json_remove(metadata_json,'$.source_path'),'$.download_url','https://huggingface.co/unknown.gguf')",
])
def test_migration_keeps_conflicting_or_inexact_source_evidence_blocked(historical_db, change):
    with sqlite3.connect(historical_db) as db:
        db.execute(f'UPDATE model_versions SET metadata_json={change} WHERE id=3')
    assert run(historical_db)['models'][2]['status'] == 'blocked'


def test_migration_rolls_back_whole_batch_after_a_failed_write(historical_db):
    reviewed = run(historical_db)
    with sqlite3.connect(historical_db) as db:
        db.execute("""CREATE TRIGGER simulated_failure BEFORE INSERT ON model_admission_history
            WHEN NEW.model_id=2 BEGIN SELECT RAISE(ABORT,'injected failure'); END""")
        db.execute('BEGIN IMMEDIATE')
        with pytest.raises(sqlite3.IntegrityError, match='injected failure'):
            apply_plan(db, reviewed, load_manifest())
        assert db.execute('SELECT COUNT(*) FROM model_admission_history').fetchone() == (8,)
        assert db.execute("""SELECT 1 FROM model_admission_decisions
            WHERE json_type(snapshot_json,'$.artifact_pin') IS NOT NULL""").fetchone() is None


def test_migration_refuses_stale_plan_or_existing_regression(historical_db):
    reviewed = run(historical_db)
    with sqlite3.connect(historical_db) as db:
        db.execute('BEGIN IMMEDIATE')
        db.execute("UPDATE model_admission_decisions SET status='revoked' WHERE model_id=1")
        with pytest.raises(AllowlistError, match='zmieniły'):
            apply_plan(db, reviewed, load_manifest())
    blocked = run(historical_db)
    with sqlite3.connect(historical_db) as db:
        db.execute('BEGIN IMMEDIATE')
        with pytest.raises(AllowlistError, match='Nierozliczony'):
            apply_plan(db, blocked, load_manifest())
