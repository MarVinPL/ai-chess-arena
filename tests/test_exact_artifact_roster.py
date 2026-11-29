import json

import pytest

import league
import model_admission
import model_allowlist
import server

REVISION = 'a' * 40


@pytest.fixture(autouse=True)
def isolated_arena(tmp_path, monkeypatch):
    monkeypatch.setattr(league, 'DB', tmp_path / 'arena.sqlite3')
    monkeypatch.setattr(league, 'MODEL_DIR', tmp_path / 'managed')
    monkeypatch.delenv('ARENA_PHONE_INFERENCE_ENABLED', raising=False)
    monkeypatch.setattr(server, 'llm_runtime_available', lambda: True)
    league.init()


def add_model(version_key):
    repo = f'owner/{version_key}'
    source = f'https://huggingface.co/{repo}'
    with league.connect() as db:
        model_id = db.execute("INSERT INTO league_models(name,created_at) VALUES(?,'test')",
                              (version_key,)).lastrowid
        versions = []
        for quant, digest in [('Q4_K_M', 'a' * 64), ('Q4_0', 'b' * 64)]:
            path = f'{quant}.gguf'
            metadata = {'repo_id': repo, 'revision': REVISION, 'source_path': path,
                        'download_url': f'{source}/resolve/{REVISION}/{path}'}
            version_id = db.execute("""INSERT INTO model_versions
                (model_id,version_key,filename,sha256,size_bytes,source,license,license_verified,
                 metadata_json,created_at) VALUES(?,?,?,?,100,?,'MIT',1,?,'test')""",
                (model_id, quant, path, digest, source, json.dumps(metadata))).lastrowid
            versions.append(version_id)
        snapshot = json.dumps({
            'model_id': model_id, 'repo_id': repo, 'revision': REVISION,
            'status': 'eligible', 'license': 'MIT', 'admission_scope': ['PURE_AI'],
            'artifact_pin': {'version_id': versions[0], 'source_path': 'Q4_K_M.gguf',
                             'sha256': 'a' * 64, 'size_bytes': 100},
        })
        db.execute("""INSERT INTO model_admission_decisions
            (model_id,status,actor,decided_at,repo_id,revision,snapshot_json)
            VALUES(?,'admitted','arena','test',?,?,?)""", (model_id, repo, REVISION, snapshot))
        db.execute("""INSERT INTO model_admission_history
            (model_id,event,actor,occurred_at,repo_id,revision,snapshot_json)
            VALUES(?,'admitted','arena','test',?,?,?)""", (model_id, repo, REVISION, snapshot))
    return model_id, *versions


def roster(tournament_id):
    with league.connect() as db:
        return dict(db.execute('SELECT model_id,version_id FROM tournament_entries WHERE tournament_id=?',
                               (tournament_id,)))


def test_round_robin_and_preflight_use_exact_pin_and_keep_historical_roster():
    model, allowed, other = add_model('alpha')
    opponent, opponent_version, _ = add_model('beta')
    tournament_id = league.create_round_robin('Synthetic arena')['id']
    assert roster(tournament_id) == {model: allowed, opponent: opponent_version}
    assert server.tournament_preflight(tournament_id)['ready']
    with league.connect() as db:
        db.execute('UPDATE tournament_entries SET version_id=? WHERE tournament_id=? AND model_id=?',
                   (other, tournament_id, model))
    result = server.tournament_preflight(tournament_id)
    assert not result['ready']
    assert any('dokładnego przypięcia' in reason for reason in result['blocked'][0]['reasons'])
    assert roster(tournament_id)[model] == other


def test_prestart_and_late_admission_never_choose_newest_quantization():
    add_model('alpha')
    add_model('beta')
    tournament_id = league.create_round_robin('Synthetic arena')['id']
    new_model, allowed_version, _ = add_model('prestart')
    league.add_prestart_tournament_entries(tournament_id, [new_model])
    assert roster(tournament_id)[new_model] == allowed_version
    league.initialize_late_admission_quota(tournament_id)
    with league.connect() as db:
        db.execute("UPDATE tournaments SET status='stopped' WHERE id=?", (tournament_id,))
    late_a, allowed_a, _ = add_model('late-a')
    late_b, allowed_b, _ = add_model('late-b')
    child_id = league.create_late_admission_batch(tournament_id, [late_a, late_b])['qualification_tournament_id']
    assert roster(child_id) == {late_a: allowed_a, late_b: allowed_b}


def test_revocation_preserves_pin_and_never_falls_back_to_newer_version():
    model, allowed, _ = add_model('alpha')
    add_model('beta')
    with league.connect() as db:
        model_admission.apply_decision(db, model_id=model, action='revoke', confirm=True, reason='synthetic')
        stored = db.execute('SELECT snapshot_json FROM model_admission_decisions WHERE model_id=?',
                            (model,)).fetchone()[0]
        assert json.loads(stored)['artifact_pin']['version_id'] == allowed
        entry = model_allowlist.load_allowlist(db)['models'][0]
        assert entry['version_id'] == allowed
        assert entry['status'] == 'blocked'
        with pytest.raises(model_allowlist.AllowlistError):
            model_allowlist.roster_model_version(db, model_id=model, scope='PURE_AI')
    tournament_id = league.create_round_robin('Synthetic visible blocked model')['id']
    assert roster(tournament_id)[model] is None
    assert not server.tournament_preflight(tournament_id)['ready']


def test_legacy_decision_visible_but_cannot_authorize_new_roster_or_preflight():
    model, allowed, newer = add_model('legacy')
    add_model('opponent')
    historical = league.create_round_robin('Historical')['id']
    with league.connect() as db:
        for table in ('model_admission_decisions', 'model_admission_history'):
            db.execute(f"UPDATE {table} SET snapshot_json=json_remove(snapshot_json,'$.artifact_pin') WHERE model_id=?", (model,))
        entry = next(e for e in model_allowlist.load_allowlist(db)['models'] if e['model_id'] == model)
        assert entry['status'] == 'blocked'
        assert entry['version_id'] == newer
        assert not entry['exact_artifact_pin']
        with pytest.raises(model_allowlist.AllowlistError):
            model_allowlist.roster_model_version(db, model_id=model, scope='PURE_AI')
    assert roster(historical)[model] == allowed
    assert not server.tournament_preflight(historical)['ready']
    planned = league.create_round_robin('New')['id']
    assert roster(planned)[model] is None


def test_exact_restore_requires_explicit_pin_and_keeps_history():
    model, allowed, other = add_model('restore')
    with league.connect() as db:
        model_admission.apply_decision(db, model_id=model, action='revoke', confirm=True, reason='test revoke')
        proposal = next(e for e in model_admission.list_decisions(db) if e['model_id'] == model)['restore_proposal']
        args = dict(model_id=model, action='admit', confirm=True, version_id=allowed,
                    artifact_pin=proposal['artifact_pin'], expected_decision_id=proposal['decision_id'])
        with pytest.raises(ValueError):
            model_admission.apply_decision(db, **{**args, 'version_id':other})
        with pytest.raises(ValueError):
            model_admission.apply_decision(db, **{**args, 'expected_decision_id':0})
        db.execute("UPDATE model_versions SET sha256=? WHERE id=?", ('c'*64,allowed))
        with pytest.raises(ValueError):
            model_admission.apply_decision(db, **args)
        assert db.execute('SELECT status FROM model_admission_decisions WHERE model_id=?',(model,)).fetchone()[0] == 'revoked'
        assert db.execute('SELECT COUNT(*) FROM model_admission_history WHERE model_id=?',(model,)).fetchone()[0] == 2
        db.execute("UPDATE model_versions SET sha256=? WHERE id=?", ('a'*64,allowed))
        result = model_admission.apply_decision(db, **args)
        assert model_allowlist.resolve_admitted_artifact(db,model_id=model,version_id=allowed,scope='PURE_AI')['decision_id'] == result['decision_id']
        assert db.execute('SELECT COUNT(*) FROM model_admission_history WHERE model_id=?',(model,)).fetchone()[0] == 3


def test_first_admission_requires_formal_exact_evidence_and_is_atomic():
    model, allowed, other = add_model('first')
    with league.connect() as db:
        raw = db.execute('SELECT snapshot_json FROM model_admission_decisions WHERE model_id=?',(model,)).fetchone()[0]
        evidence = json.loads(raw)
        evidence.update(decision_reference='synthetic owner decision',
                        license_evidence=['https://example.test/license'],
                        restrictions=[], license_requirements={'obligations':[]})
        db.execute('DELETE FROM model_admission_decisions WHERE model_id=?',(model,))
        db.execute('DELETE FROM model_admission_history WHERE model_id=?',(model,))
        args = dict(model_id=model, action='admit', confirm=True, version_id=allowed,
                    artifact_pin=evidence['artifact_pin'])
        with pytest.raises(ValueError):
            model_admission.apply_decision(db, **args)
        with pytest.raises(ValueError):
            model_admission.apply_decision(db, **{**args,'version_id':other}, owner_evidence=evidence)
        db.execute('UPDATE model_versions SET license_verified=0 WHERE id=?',(allowed,))
        with pytest.raises(ValueError):
            model_admission.apply_decision(db, **args, owner_evidence=evidence)
        assert not db.execute('SELECT 1 FROM model_admission_decisions WHERE model_id=?',(model,)).fetchone()
        assert not db.execute('SELECT 1 FROM model_admission_history WHERE model_id=?',(model,)).fetchone()
        db.execute('UPDATE model_versions SET license_verified=1 WHERE id=?',(allowed,))
        result = model_admission.apply_decision(db, **args, owner_evidence=evidence)
        resolved = model_allowlist.resolve_admitted_artifact(db,model_id=model,version_id=allowed,scope='PURE_AI')
        assert resolved['decision_id'] == result['decision_id']
        assert db.execute('SELECT snapshot_json FROM model_admission_decisions WHERE model_id=?',(model,)).fetchone()[0] == db.execute('SELECT snapshot_json FROM model_admission_history WHERE model_id=?',(model,)).fetchone()[0]
        with pytest.raises(ValueError):
            model_admission.apply_decision(db, **args, owner_evidence=evidence)


def test_local_owner_entrypoint_dry_run_and_concurrent_first_admission(tmp_path):
    import hashlib
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from scripts.admit_exact_model import execute
    model, allowed, _ = add_model('admin')
    with league.connect() as db:
        evidence = json.loads(db.execute('SELECT snapshot_json FROM model_admission_decisions WHERE model_id=?',(model,)).fetchone()[0])
        evidence.update(decision_reference='synthetic formal decision',
            license_evidence=['https://example.test/license'],
            restrictions=[], license_requirements={'obligations':[]})
        db.execute('DELETE FROM model_admission_decisions WHERE model_id=?',(model,))
        db.execute('DELETE FROM model_admission_history WHERE model_id=?',(model,))
    path = tmp_path / 'evidence.json'
    path.write_text(json.dumps(evidence))
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    assert not execute(league.DB,path,expected_sha256=digest)['applied']
    with league.connect() as db:
        assert not db.execute('SELECT 1 FROM model_admission_decisions').fetchone()
    with pytest.raises(ValueError,match='digest mismatch'):
        execute(league.DB,path,expected_sha256='0'*64,confirm=True)
    barrier = Barrier(2)
    def attempt():
        barrier.wait()
        try:
            return execute(league.DB,path,expected_sha256=digest,confirm=True)['applied']
        except ValueError:
            return False
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(lambda _: attempt(),range(2))) == [False,True]
    with league.connect() as db:
        assert db.execute('SELECT COUNT(*) FROM model_admission_history').fetchone()[0] == 1
        assert model_allowlist.resolve_admitted_artifact(db,model_id=model,version_id=allowed,scope='PURE_AI')
