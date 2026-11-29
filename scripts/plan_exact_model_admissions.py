#!/usr/bin/env python3
"""Read-only plan for pinning legacy #259 decisions to exact GGUF versions."""
from contextlib import closing
from pathlib import Path
from urllib.parse import quote
import argparse
import json
import sqlite3
import sys
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from model_allowlist import (
    AllowlistError, OWNER_ADMISSION_KEY, _read_mapping, declared_artifact_version,
    resolve_admitted_artifact,
)
from model_exclusions import is_excluded_model_identity
from model_manifest import load_manifest, validate_manifest


def _legacy_identity(snapshot):
    # Earlier migrations enriched the current license terms without rewriting
    # historical events. Compare only the actual decision identity and scope.
    return tuple(snapshot.get(key) for key in (
        'model_id', 'repo_id', 'revision', 'status', 'license', 'admission_scope',
    ))


def _proposal(connection, artifact):
    model_id = artifact['model_id']
    exact = declared_artifact_version(connection, model_id)
    if exact is not None:
        current = resolve_admitted_artifact(connection, model_id=model_id, version_id=exact, scope='PURE_AI')
        return {'status': 'already_pinned', 'version_id': exact, 'decision_id': current['decision_id']}
    decision = connection.execute('''SELECT d.status,d.repo_id,d.revision,d.snapshot_json,
               h.id,h.event,h.repo_id,h.revision,h.snapshot_json
        FROM model_admission_decisions d
        JOIN model_admission_history h ON h.id=(
            SELECT MAX(id) FROM model_admission_history WHERE model_id=d.model_id
        ) WHERE d.model_id=?''', (model_id,)).fetchone()
    repo, revision = artifact['repo_id'], artifact['revision']
    if not decision or decision[:3] != ('admitted', repo, revision) or decision[5:8] != (
        'admitted', repo, revision,
    ):
        raise AllowlistError('Brak zgodnej aktywnej decyzji i historii')
    current = _read_mapping(decision[3], context='decyzja #259')
    history = _read_mapping(decision[8], context='historia #259')
    identity = _legacy_identity(current)
    if (current.get('owner_admission') != OWNER_ADMISSION_KEY or identity != _legacy_identity(history)
            or identity[:3] != (model_id, repo, revision)
            or identity[3] not in ('eligible', 'restricted')
            or identity[4:] != (artifact['license'], ['PURE_AI'])
            or artifact.get('arena_admission') is not None
            or artifact['license_review_status'] in ('incompatible', 'evidence_missing')):
        raise AllowlistError('Brak zgodnego dowodu właściciela lub warunków licencji')

    source = f'https://huggingface.co/{repo}'
    source_path = artifact['source_path']
    url = f'{source}/resolve/{revision}/{quote(source_path, safe="/")}'
    matches = []
    for version_id, registry_source, metadata_json, name in connection.execute('''SELECT
            v.id,v.source,v.metadata_json,m.name FROM model_versions v
        JOIN league_models m ON m.id=v.model_id
        WHERE v.model_id=? AND m.active=1 AND m.format='PURE_AI'
          AND v.license_verified=1 AND lower(v.license)=? AND v.sha256=? AND v.size_bytes=?''',
        (model_id, artifact['license'], artifact['sha256'], artifact['size_bytes']),
    ):
        metadata = _read_mapping(metadata_json, context=f'wersja {version_id}')
        missing_path = 'source_path' not in metadata
        # The recorded canonical URL already names the exact path at this
        # revision. Recover only an absent field after matching the manifest.
        if (tuple(metadata.get(key) for key in ('repo_id', 'revision', 'download_url'))
                == (repo, revision, url)
                and (missing_path or metadata['source_path'] == source_path)
                and registry_source in (source, source + '/', url)
                and not is_excluded_model_identity(name=name, source=registry_source, metadata=metadata)):
            matches.append((version_id, missing_path))
    if len(matches) != 1:
        raise AllowlistError('Brak jednej wersji zgodnej z historycznym manifestem')
    (version_id, missing_path), = matches
    return {
        'status': 'proposed',
        'previous_decision_id': decision[4],
        'artifact_pin': {
            'version_id': version_id, 'source_path': source_path,
            'sha256': artifact['sha256'], 'size_bytes': artifact['size_bytes'],
        },
        'fill_source_path': missing_path,
    }


def plan(connection, manifest):
    validate_manifest(manifest)
    artifacts = {item['model_id']: item for item in manifest['models']}
    results = []
    for model_id in range(1, 9):
        if model_id == 6:
            result = {'status': 'withheld', 'reason': 'Wymaganie 18+ pozostaje do osobnego rozliczenia'}
        else:
            try:
                if model_id not in artifacts:
                    raise AllowlistError('Brak wpisu historycznego manifestu')
                result = _proposal(connection, artifacts[model_id])
            except AllowlistError as exc:
                result = {'status': 'blocked', 'reason': str(exc)}
        results.append({'model_id': model_id, **result})
    return {'apply': False, 'models': results}


def apply_plan(connection, expected_plan, manifest):
    """Bind approved pins atomically without rewriting any historical record.

    The caller owns the SQLite write transaction and its backup. The CLI below
    remains read-only. Refuse a changed plan or any unresolved historical proof.
    """
    if not connection.in_transaction:
        raise ValueError('Migracja wymaga transakcji zapisu SQLite')
    connection.execute('SAVEPOINT exact_model_admissions')
    try:
        current = plan(connection, manifest)
        if current != expected_plan:
            raise AllowlistError('Dane zmieniły się od dry-run')
        if any(row['status'] == 'blocked' for row in current['models']):
            raise AllowlistError('Nierozliczony dowód historycznego dopuszczenia')
        if connection.execute("""SELECT 1 FROM tournaments
            WHERE status IN ('starting','running','stopping') LIMIT 1""").fetchone():
            raise AllowlistError('Nie zmieniaj przypięć podczas działania turnieju')
        changed = []
        for candidate in current['models']:
            if candidate['status'] != 'proposed':
                continue
            model_id, pin = candidate['model_id'], candidate['artifact_pin']
            repo, revision, previous = connection.execute('''SELECT repo_id,revision,snapshot_json
                FROM model_admission_decisions WHERE model_id=? AND status='admitted' ''',
                (model_id,)).fetchone()
            if candidate['fill_source_path']:
                connection.execute('''UPDATE model_versions SET metadata_json =
                    json_insert(metadata_json,'$.source_path',?) WHERE id=? AND model_id=?''',
                    (pin['source_path'], pin['version_id'], model_id))
            snapshot = _read_mapping(previous, context=f'model {model_id}: decyzja przypięcia')
            updated = json.dumps({**snapshot, 'artifact_pin': pin}, ensure_ascii=False, sort_keys=True)
            occurred = datetime.now(timezone.utc).isoformat(timespec='seconds')
            reason = f"Dokładne przypięcie decyzji #{candidate['previous_decision_id']}"
            if candidate['fill_source_path']:
                reason += ' z uzupełnieniem ścieżki na podstawie przypiętego URL i manifestu'
            connection.execute('''UPDATE model_admission_decisions SET snapshot_json=?
                WHERE model_id=? AND status='admitted' ''', (updated, model_id))
            connection.execute('''INSERT INTO model_admission_history
                (model_id,event,actor,occurred_at,reason,repo_id,revision,snapshot_json)
                VALUES(?,'admitted','arena:artifact-pin',?,?,?,?,?)''',
                (model_id, occurred, reason, repo, revision, updated))
            resolve_admitted_artifact(
                connection, model_id=model_id, version_id=pin['version_id'], scope='PURE_AI',
            )
            changed.append(model_id)
    except Exception:
        connection.execute('ROLLBACK TO exact_model_admissions')
        raise
    finally:
        connection.execute('RELEASE exact_model_admissions')
    return changed


def run(path: Path):
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)) as connection:
        connection.execute('PRAGMA query_only=ON')
        connection.execute('BEGIN')
        return plan(connection, load_manifest())


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(run(args.db), ensure_ascii=False, sort_keys=True))
