"""#869 E2: the nord pack as an admitted league player and v5 phone jobs."""
import json
import re
import sqlite3
from pathlib import Path

import chess
import pytest

import league
import model_allowlist
import nord_pack_manifest as nord
from nord_model_registration import register_nord_model
from remote_worker_inference_delivery import WorkerInferenceDelivery
from remote_worker_phone_move_provider import (
    ArenaPhoneMoveProvider, ArenaPhonePoolProvider, PhoneMoveUnavailable, player_engine,
    required_readiness,
)
from remote_worker_tokens import WorkerTokenStore

ROOT = Path(__file__).resolve().parents[1]
WORKER = 'android_1234567890abcdef'


def test_python_pins_equal_android_worker_pins():
    source = (ROOT / 'remote_worker_gui/src-tauri/src/android_nord_engine.rs').read_text()
    files = tuple(
        (name, int(size.replace('_', '')), sha) for name, size, sha in re.findall(
            r'PackFile \{ name: "([^"]+)", size: ([0-9_]+), sha256: "([0-9a-f]{64})" \}', source))
    assert files == nord.FILES
    assert f'PACK_HF_REVISION: &str = "{nord.REVISION}"' in source
    assert f'ENGINE_SOURCE_COMMIT: &str = "{nord.ENGINE_SOURCE_COMMIT}"' in source
    assert nord.MANIFEST_SHA256 == 'da20b04b246c313f6e423b56bfdaf43380dcc0f1b718e7b40ea09ebc5a9b6452'
    assert nord.canonical_manifest().startswith(b'arena-nord-pack-v1\n')


@pytest.fixture
def league_db(tmp_path, monkeypatch):
    monkeypatch.setattr(league, 'DB', tmp_path / 'league.sqlite3')
    league.init()
    connection = league.connect()
    connection.isolation_level = None
    yield tmp_path / 'league.sqlite3', connection
    connection.close()


def register(connection):
    return register_nord_model(
        connection, license_name='apache-2.0',
        license_evidence=['https://huggingface.co/off-grid-ai/qwen4-35b-a3b-phone'],
        decision_reference='Issue #869')


def test_registration_admits_the_pinned_pack_once(league_db):
    _, connection = league_db
    created = register(connection)
    approval = model_allowlist.resolve_admitted_artifact(
        connection, model_id=created['model_id'], version_id=created['version_id'], scope='PURE_AI')
    assert approval['sha256'] == nord.MANIFEST_SHA256 == created['sha256']
    assert (approval['source_path'], approval['size_bytes']) == (nord.SOURCE_PATH, nord.TOTAL_BYTES)
    assert approval['decision_id'] == created['decision_id']
    row = connection.execute('SELECT runtime FROM model_versions WHERE id=?',
                             (created['version_id'],)).fetchone()
    assert player_engine(row[0]) == 'nord'
    with pytest.raises(ValueError):
        register(connection)
    assert connection.execute('SELECT COUNT(*) FROM league_models').fetchone()[0] == 1


@pytest.mark.parametrize('column,value', [
    ('sha256', 'c' * 64), ('size_bytes', 123), ('runtime', 'llamafile'),
    ('metadata_json', None),
])
def test_tampered_pack_row_is_not_admitted(league_db, column, value):
    _, connection = league_db
    created = register(connection)
    if column == 'metadata_json':
        meta = json.loads(connection.execute('SELECT metadata_json FROM model_versions').fetchone()[0])
        meta['pack_manifest_sha256'] = 'd' * 64
        value = json.dumps(meta)
    connection.execute(f'UPDATE model_versions SET {column}=? WHERE id=?', (value, created['version_id']))
    with pytest.raises(model_allowlist.AllowlistError):
        model_allowlist.resolve_admitted_artifact(
            connection, model_id=created['model_id'], version_id=created['version_id'], scope='PURE_AI')


def test_pack_is_never_offered_as_a_phone_gguf_download(league_db):
    _, connection = league_db
    created = register(connection)
    from remote_worker_model_registry import WorkerModelRegistryError, _approved_gguf_in_snapshot
    from remote_worker_resource_reservations import _native_preparation_artifact
    with pytest.raises(WorkerModelRegistryError):
        _approved_gguf_in_snapshot(connection, nord.MANIFEST_SHA256)
    with pytest.raises(ValueError):
        _native_preparation_artifact(connection, created['model_id'], created['version_id'])


def test_nord_dispatch_stays_off_without_flag(monkeypatch):
    monkeypatch.delenv('ARENA_NORD_DISPATCH_ENABLED', raising=False)
    with pytest.raises(ValueError):
        required_readiness('nord', 'standard')
    assert required_readiness('llama.cpp', 'elimination') == (3, 'llama.cpp')
    monkeypatch.setenv('ARENA_NORD_DISPATCH_ENABLED', '1')
    assert required_readiness('nord', 'standard') == (5, 'nord')
    with pytest.raises(ValueError):
        required_readiness('vllm', 'standard')


def phone(tmp_path, protocol, engine):
    from assignment_admission_fixture import seed_assignment_admission
    db = tmp_path / 'remote_phone.sqlite'
    seed_assignment_admission(db, 'a' * 64)
    delivery = WorkerInferenceDelivery(db, clock=lambda: 1000.0)
    token = WorkerTokenStore(db, clock=delivery.clock).issue(WORKER)
    assert delivery.register_local_ready(WORKER, 'a' * 64, protocol, machine_token=token,
                                         engine_id=engine) == 'ready'
    return db, delivery


def player():
    from assignment_admission_fixture import FIXTURE_SELECTOR
    return {'model_sha256': 'a' * 64, 'engine_id': 'nord', 'model_id': FIXTURE_SELECTOR['model_id'],
            'version_id': FIXTURE_SELECTOR['version_id'], 'decision_id': FIXTURE_SELECTOR['decision_id']}


def test_pool_sends_v5_nord_job_only_to_nord_phone(tmp_path, monkeypatch):
    monkeypatch.setenv('ARENA_NORD_DISPATCH_ENABLED', '1')
    db, delivery = phone(tmp_path, 5, 'nord')
    seen = []
    pool = ArenaPhonePoolProvider(db, clock=lambda: 1000.0, sleep=lambda _s: None, timeout_seconds=1,
                                  on_assignment=lambda *a: seen.append(a))
    clock = iter([1000.0, 1000.0, 1002.0, 1002.0])
    with pytest.raises(PhoneMoveUnavailable, match='expired'):
        pool.active_provider = None
        provider_clock = lambda: next(clock, 1002.0)
        pool.clock = provider_clock
        pool(chess.Board(), player(), None, {'max_tokens': 16})
    job = delivery.poll_assigned_job(WORKER)['job']
    assert (job['version'], job['engine_id'], job['variant']) == (5, 'nord', 'standard')
    assert seen and seen[0][0] == WORKER


def test_pool_refuses_nord_player_on_llama_phone(tmp_path, monkeypatch):
    monkeypatch.setenv('ARENA_NORD_DISPATCH_ENABLED', '1')
    db, delivery = phone(tmp_path, 4, None)
    pool = ArenaPhonePoolProvider(db, clock=lambda: 1000.0, sleep=lambda _s: None, timeout_seconds=1)
    with pytest.raises(PhoneMoveUnavailable, match='No ready phone'):
        pool(chess.Board(), player(), None, {'max_tokens': 16})
    assert delivery.poll_assigned_job(WORKER)['state'] != 'assigned'


def test_pool_refuses_nord_player_without_flag(tmp_path, monkeypatch):
    monkeypatch.delenv('ARENA_NORD_DISPATCH_ENABLED', raising=False)
    db, _ = phone(tmp_path, 5, 'nord')
    pool = ArenaPhonePoolProvider(db, clock=lambda: 1000.0, sleep=lambda _s: None, timeout_seconds=1)
    with pytest.raises(PhoneMoveUnavailable, match='engine'):
        pool(chess.Board(), player(), None, {'max_tokens': 16})


def test_single_provider_rejects_unknown_engine(tmp_path):
    db, _ = phone(tmp_path, 5, 'nord')
    with pytest.raises(ValueError):
        ArenaPhoneMoveProvider(db, WORKER, engine_id='vllm')


def test_cli_writes_to_the_database_the_server_uses(tmp_path, monkeypatch):
    """The CLI must follow ARENA_DATABASE_PATH like server.py, not the code dir."""
    import nord_model_registration
    target = tmp_path / 'prod.sqlite3'
    monkeypatch.setenv('ARENA_DATABASE_PATH', str(target))
    monkeypatch.setattr(league, 'DB', tmp_path / 'wrong.sqlite3')
    assert nord_model_registration.main([
        '--license', 'apache-2.0',
        '--license-evidence', 'https://huggingface.co/off-grid-ai/qwen4-35b-a3b-phone',
        '--decision-reference', 'Issue #869', '--confirm']) == 0
    assert not (tmp_path / 'wrong.sqlite3').exists()
    with sqlite3.connect(target) as connection:
        assert connection.execute('SELECT runtime FROM model_versions WHERE sha256=?',
                                  (nord.MANIFEST_SHA256,)).fetchone() == ('nord',)


def test_tournament_entry_status_accepts_the_registered_nord_pack(league_db):
    """#869: the multi-file pack is a pinned manifest, never a VPS download."""
    _, connection = league_db
    created = register(connection)
    connection.execute('BEGIN')
    tid = connection.execute(
        "INSERT INTO tournaments(name,format,created_at,rules_version,qualification_percent) "
        "VALUES('t','PURE_AI','2026-12-22T00:00:00Z','2',80)").lastrowid
    connection.execute('INSERT INTO tournament_entries(tournament_id,model_id,version_id) VALUES(?,?,?)',
                       (tid, created['model_id'], created['version_id']))
    connection.execute('COMMIT')
    (entry,) = league.tournament_entry_status(tid, db=connection)
    assert entry['blockers'] == [] and entry['manifest_ready'] is True
    assert entry['download_on_demand'] is False
    connection.execute("UPDATE model_versions SET size_bytes=size_bytes+1 WHERE id=?", (created['version_id'],))
    (entry,) = league.tournament_entry_status(tid, db=connection)
    assert entry['blockers'] == ['niekompletny lub nieprzypięty manifest']


def test_registered_nord_pack_passes_tournament_admission(league_db):
    """#869: preflight's allowlist check must not ask the pack for a GGUF URL."""
    _, connection = league_db
    created = register(connection)
    entry = {e['model_id']: e for e in model_allowlist.load_allowlist(connection)['models']}[created['model_id']]
    assert entry['block_reason'] is None and entry['exact_artifact_pin'] is True
    assert model_allowlist.tournament_admission_blockers(
        entry, model_id=created['model_id'], version_id=created['version_id'],
        repo_id=nord.REPO_ID, revision=nord.REVISION, license_name='apache-2.0',
        license_verified=True, tournament_format='PURE_AI') == []


def test_passkey_check_is_skipped_for_nord_players():
    """#869: the Passkey check needs the VPS runtime, where nord never runs."""
    source = (ROOT / 'server.py').read_text()
    body = source.split('def ensure_player_test(player, pairing):', 1)[1].split('known_rows', 1)[0]
    # The rule itself (nord and phone tournaments) is covered in test_passkey_test.py.
    assert '_passkey_test_applies(player, phone_inference_enabled)' in body and 'tested_players.add(player_id)' in body
