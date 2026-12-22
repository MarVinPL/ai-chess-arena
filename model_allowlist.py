"""SQLite-backed tournament allowlist.

The only authority is model_admission_decisions plus pinned model_versions.
No Git checkout, origin/main, JSON allowlist, or repository state is consulted.
"""
from __future__ import annotations

import json
import re
import sqlite3
from urllib.parse import quote, urlsplit

from model_exclusions import is_excluded_model_identity

OWNER_ADMISSION_KEY = 'issue-259-2026-11-22'

_SHA = re.compile(r'^[0-9a-f]{40}$')
_SHA256 = re.compile(r'^[0-9a-f]{64}$')
_REPO = re.compile(r'^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$')


class AllowlistError(ValueError):
    """A stored admission decision or pinned artifact is invalid."""


def _read_mapping(raw: str, *, context: str) -> dict:
    try:
        data = json.loads(raw or '{}')
    except (TypeError, ValueError) as exc:
        raise AllowlistError(f'Nieprawidłowe dane JSON: {context}') from exc
    if not isinstance(data, dict):
        raise AllowlistError(f'Nieprawidłowa struktura JSON: {context}')
    return data


def declared_artifact_version(connection: sqlite3.Connection, model_id: int) -> int | None:
    """Read the declared version, rejecting loss of an earlier exact pin."""
    row = connection.execute('SELECT snapshot_json FROM model_admission_decisions WHERE model_id=?',
                             (model_id,)).fetchone()
    snapshot = _read_mapping(row[0], context=f'model {model_id}: decision') if row else {}
    if 'artifact_pin' in snapshot:
        pin = snapshot['artifact_pin']
        version_id = pin.get('version_id') if isinstance(pin, dict) else None
        if type(version_id) is not int or version_id < 1:
            raise AllowlistError('Nieprawidłowe przypięcie wersji GGUF')
        return version_id
    previous = connection.execute('''SELECT 1 FROM model_admission_history
        WHERE model_id=? AND CASE WHEN json_valid(snapshot_json)
            THEN json_type(snapshot_json, '$.artifact_pin') END IS NOT NULL LIMIT 1''',
        (model_id,)).fetchone()
    if previous:
        raise AllowlistError('Brak aktualnego dokładnego przypięcia GGUF')
    return None


def roster_model_version(connection, *, model_id, scope):
    """Return the admitted version or a legacy catalogue placeholder for planning."""
    exact = declared_artifact_version(connection, model_id)
    if exact is not None:
        return resolve_admitted_artifact(
            connection, model_id=model_id, version_id=exact, scope=scope,
        )['version_id']
    raise AllowlistError("Brak dokładnego przypięcia GGUF")


def _legacy_catalogue_version(connection, model_id):
    row = connection.execute('SELECT id FROM model_versions WHERE model_id=? ORDER BY id DESC LIMIT 1',
                             (model_id,)).fetchone()
    return row[0] if row else None


def _resolve_nord_pack(row, snapshot, metadata, *, model_id, version_id, scope, license_name):
    """#869 E2: the pinned multi-file Qwen4 nord pack instead of one GGUF.

    Identity is the manifest digest compiled into the code; the database can
    only select it, never redefine it. No download URL: phones fetch the pack
    themselves from the pinned revision.
    """
    import nord_pack_manifest as nord
    pin = nord.artifact_pin(version_id)
    if ((row['repo_id'], row['revision']) != (nord.REPO_ID, nord.REVISION) or
            metadata.get('source_path') != nord.SOURCE_PATH or
            metadata.get('pack_manifest_sha256') != nord.MANIFEST_SHA256 or
            (row['sha256'], row['size_bytes']) != (pin['sha256'], pin['size_bytes']) or
            snapshot.get('artifact_pin') != pin or 'draft_pin' in snapshot or
            row['source'] != f'https://huggingface.co/{nord.REPO_ID}' or
            is_excluded_model_identity(name=row['name'], source=row['source'], metadata=metadata)):
        raise AllowlistError('Pakiet nord różni się od przypiętego manifestu')
    return {
        **pin, 'model_id': model_id, 'decision_id': row['decision_id'], 'repo_id': nord.REPO_ID,
        'revision': nord.REVISION, 'scope': scope, 'license': license_name,
    }


def resolve_admitted_artifact(connection: sqlite3.Connection, *,
                             model_id: int, version_id: int, scope: str) -> dict:
    """Return the exact active GGUF decision from the caller's SQLite snapshot.

    A caller reserving resources must pass its own write transaction. This
    reads no local files and never infers a pin for a historical decision.
    """
    if (type(model_id) is not int or model_id < 1 or
            type(version_id) is not int or version_id < 1 or
            not isinstance(scope, str) or not scope.strip()):
        raise AllowlistError('Wymagane są identyfikatory modelu, wersji i zakres')
    # Older isolated schemas have no runtime column: those are GGUF only.
    runtime_column = ('v.runtime' if 'runtime' in {
        r[1] for r in connection.execute('PRAGMA table_info(model_versions)')} else "''")
    cursor = connection.execute('''SELECT d.repo_id,d.revision,d.snapshot_json,d.status,
        m.name,m.active,m.format,v.license,v.license_verified,v.sha256,v.size_bytes,
        v.source,v.metadata_json,''' + runtime_column + ''' AS runtime,h.id AS decision_id,h.event AS history_event,
        h.repo_id AS history_repo,h.revision AS history_revision,h.snapshot_json AS history_snapshot
        FROM model_admission_decisions d
        JOIN league_models m ON m.id=d.model_id
        JOIN model_versions v ON v.model_id=m.id AND v.id=?
        JOIN model_admission_history h ON h.id=(
            SELECT MAX(id) FROM model_admission_history WHERE model_id=d.model_id
        )
        WHERE d.model_id=?''', (version_id, model_id))
    values = cursor.fetchone()
    if values is None:
        raise AllowlistError('Brak audytowanej decyzji dla wskazanego modelu i wersji')
    row = dict(zip((col[0] for col in cursor.description), values))
    repo, revision = row['repo_id'], row['revision']
    snapshot = _read_mapping(row['snapshot_json'], context='decyzja')
    metadata = _read_mapping(row['metadata_json'], context='wersja')
    scopes = snapshot.get('admission_scope')
    if (row['status'] != 'admitted' or row['history_event'] != 'admitted' or
            (row['history_repo'], row['history_revision'], row['history_snapshot'])
            != (repo, revision, row['snapshot_json']) or
            type(snapshot.get('model_id')) is not int or
            (snapshot.get('model_id'), snapshot.get('repo_id'), snapshot.get('revision'))
            != (model_id, repo, revision) or
            snapshot.get('status') not in ('eligible', 'restricted') or
            not isinstance(scopes, list) or scope not in scopes or
            row['active'] != 1 or row['format'] != scope):
        raise AllowlistError('Brak aktywnej decyzji z wymaganym zakresem')
    if (not isinstance(repo, str) or not _REPO.fullmatch(repo) or
            any(part in ('.', '..') for part in repo.split('/')) or
            not isinstance(revision, str) or not _SHA.fullmatch(revision) or
            (metadata.get('repo_id'), metadata.get('revision')) != (repo, revision)):
        raise AllowlistError('Repozytorium lub rewizja różnią się od decyzji')
    license_name = snapshot.get('license')
    if (row['license_verified'] != 1 or not isinstance(license_name, str) or
            not license_name.strip() or not isinstance(row['license'], str) or
            row['license'].casefold() != license_name.casefold()):
        raise AllowlistError('Licencja nie odpowiada zatwierdzonej decyzji')
    if row['runtime'] == 'nord':
        return _resolve_nord_pack(row, snapshot, metadata, model_id=model_id,
                                  version_id=version_id, scope=scope, license_name=license_name)
    path = metadata.get('source_path')
    digest, size = row['sha256'], row['size_bytes']
    if (not isinstance(path, str) or not path.lower().endswith('.gguf') or
            '\\' in path or any(ord(char) < 32 or ord(char) == 127 for char in path) or
            any(part in ('', '.', '..') for part in path.split('/')) or
            not isinstance(digest, str) or not _SHA256.fullmatch(digest) or
            type(size) is not int or size < 4):
        raise AllowlistError('Brak poprawnej tożsamości artefaktu GGUF')
    pin = snapshot.get('artifact_pin')
    if (not isinstance(pin, dict) or type(pin.get('version_id')) is not int or
            type(pin.get('size_bytes')) is not int or pin != {
                'version_id': version_id, 'source_path': path, 'sha256': digest, 'size_bytes': size,
            }):
        raise AllowlistError('Artefakt różni się od dokładnego przypięcia w decyzji')
    source = f'https://huggingface.co/{repo}'
    download_url = f'{source}/resolve/{revision}/{quote(path, safe="/")}'
    if (metadata.get('download_url') != download_url or
            row['source'] not in (source, source + '/', download_url) or
            is_excluded_model_identity(name=row['name'], source=row['source'], metadata=metadata)):
        raise AllowlistError('Nieautoryzowane źródło artefaktu GGUF')
    # Older isolated schemas lack companion columns; production schema has all.
    columns = {r[1] for r in connection.execute('PRAGMA table_info(model_versions)')}
    draft_fields = ('draft_filename', 'draft_source_path', 'draft_sha256',
                    'draft_size_bytes', 'draft_download_url')
    present = set(draft_fields) & columns
    draft_pin = snapshot.get('draft_pin')
    if present and present != set(draft_fields):
        raise AllowlistError('Niekompletny schemat manifestu draft')
    if present:
        draft = connection.execute(
            'SELECT ' + ','.join(draft_fields) + ' FROM model_versions WHERE id=?',
            (version_id,)).fetchone()
        filename, draft_path, draft_sha, draft_size, draft_url = draft
        has_draft = any(value not in (None, '', 0) for value in draft)
    else:
        has_draft = False
    if has_draft:
        if (not isinstance(filename, str) or not filename or
                not isinstance(draft_path, str) or not draft_path.lower().endswith('.gguf') or
                chr(92) in draft_path or any(ord(ch) < 32 or ord(ch) == 127 for ch in draft_path) or
                any(part in ('', '.', '..') for part in draft_path.split('/')) or
                not isinstance(draft_sha, str) or not _SHA256.fullmatch(draft_sha) or
                type(draft_size) is not int or draft_size < 4 or
                not isinstance(draft_pin, dict) or type(draft_pin.get('size_bytes')) is not int or
                draft_pin != {'source_path': draft_path, 'sha256': draft_sha, 'size_bytes': draft_size} or
                draft_url != f'{source}/resolve/{revision}/{quote(draft_path, safe="/")}'):
            raise AllowlistError('Brak zgodnego audytowanego draft_pin')
    elif 'draft_pin' in snapshot:
        raise AllowlistError('Audytowany draft_pin nie ma odpowiadającego manifestu')
    return {
        **pin, 'model_id': model_id, 'decision_id': row['decision_id'], 'repo_id': repo,
        'revision': revision, 'scope': scope, 'license': license_name,
    }


def load_allowlist(connection: sqlite3.Connection) -> dict:
    """Read current admissions from SQLite, preserving their exact version pins.

    A revoked or mismatched decision stays visible as blocked, but it is never
    silently promoted into tournament eligibility. No file-system allowlist.
    """
    if not isinstance(connection, sqlite3.Connection):
        raise TypeError('Wymagane połączenie SQLite do allowlisty')
    if connection.in_transaction:
        return _load_allowlist_snapshot(connection)
    connection.execute('BEGIN')
    try:
        return _load_allowlist_snapshot(connection)
    finally:
        connection.rollback()


def _load_allowlist_snapshot(connection):
    cursor = connection.execute('''SELECT d.model_id,d.status AS decision_status,
           d.repo_id,d.revision,d.snapshot_json,
           m.name,m.active,m.format
        FROM model_admission_decisions d
        LEFT JOIN league_models m ON m.id=d.model_id
        ORDER BY d.model_id''')
    columns = [x[0] for x in cursor.description]
    entries = []
    for raw_row in cursor.fetchall():
        row = dict(zip(columns, raw_row))
        mid = row['model_id']
        decision_repo, revision = row['repo_id'], row['revision']
        snap = _read_mapping(row['snapshot_json'], context=f'model {mid}: decision')
        exact = None
        version_id = None
        reasons = []
        try:
            exact = declared_artifact_version(connection, mid)
            if exact is not None:
                version_id = exact
                if row['decision_status'] == 'admitted':
                    resolve_admitted_artifact(connection, model_id=mid, version_id=exact, scope=row['format'])
            else:
                version_id = _legacy_catalogue_version(connection, mid)
                reasons.append("Brak dokładnego przypięcia GGUF")
        except AllowlistError as exc:
            reasons.append(str(exc))
        version = connection.execute('''SELECT v.id AS version_id,v.license,v.license_verified,
                v.filename,v.sha256,v.size_bytes,v.source,v.metadata_json
            FROM (SELECT 1) LEFT JOIN model_versions v ON v.model_id=? AND v.id=?''', (mid, version_id))
        row.update(zip((col[0] for col in version.description), version.fetchone()))
        meta = _read_mapping(row['metadata_json'], context=f'model {mid}: version')
        restrictions = snap.get('restrictions', [])
        if not isinstance(restrictions, list):
            restrictions = []
        obligations = snap.get('license_requirements', {}).get('obligations', []) if isinstance(snap.get('license_requirements'), dict) else []
        if not isinstance(obligations, list):
            obligations = []
        scope = snap.get('admission_scope', [])
        if row['decision_status'] != 'admitted':
            reasons.append('decyzja dopuszczenia została cofnięta')
        if snap.get('status') not in ('eligible', 'restricted') or not isinstance(scope, list) or not scope:
            reasons.append('brak poprawnego zakresu zatwierdzonego w decyzji')
        if snap.get('model_id') != mid or snap.get('repo_id') != decision_repo or snap.get('revision') != revision:
            reasons.append('migawka decyzji nie zgadza się z kluczem modelu')
        if not isinstance(decision_repo, str) or not _REPO.fullmatch(decision_repo):
            reasons.append('nieprawidłowe repozytorium')
        if not isinstance(revision, str) or not _SHA.fullmatch(revision):
            reasons.append('nieprawidłowy SHA przypiętej rewizji')
        if row['active'] != 1 or row['version_id'] is None:
            reasons.append('brak aktywnego modelu lub jego wersji')
        if meta.get('revision') != revision or meta.get('repo_id') != decision_repo:
            reasons.append('rewizja lub repozytorium wersji nie zgadza się z decyzją SQLite')
        if row['license_verified'] != 1 or not isinstance(row['license'], str) or not row['license']:
            reasons.append('licencja wersji nie została zatwierdzona w bazie')
        if str(snap.get('license', '')).casefold() != str(row['license'] or '').casefold():
            reasons.append('licencja wersji nie zgadza się z decyzją')
        if not isinstance(row['sha256'], str) or not _SHA256.fullmatch(row['sha256'].lower()):
            reasons.append('brak poprawnego SHA-256 artefaktu')
        if (not isinstance(row['size_bytes'], int) or row['size_bytes'] <= 0 or
                (exact is None and (not isinstance(row['filename'], str) or
                                   not row['filename'].lower().endswith('.gguf')))):
            reasons.append('niekompletny opis pliku GGUF')
        src = row['source'] or ''
        parsed = urlsplit(src)
        if parsed.scheme != 'https' or parsed.netloc.lower() != 'huggingface.co' or not (
            parsed.path.strip('/') == decision_repo or parsed.path.strip('/').startswith(decision_repo + '/resolve/')):
            reasons.append('źródło pliku nie zgadza się z zatwierdzonym repozytorium')
        url = meta.get('download_url')
        # #869: a nord pack has no single download URL; its exact pin was
        # already checked above against the compiled pack manifest.
        nord_pack = exact is not None and meta.get('engine') == 'nord'
        if nord_pack:
            pass
        elif not isinstance(url, str) or f'/resolve/{revision}/' not in url or not url.startswith('https://huggingface.co/' + decision_repo + '/'):
            reasons.append('brak przypiętego HTTPS URL artefaktu')
        if is_excluded_model_identity(name=row['name'] or '', source=src, metadata=meta):
            reasons.append('repozytorium wyłączone z Areny')
        if not row['format'] in scope:
            reasons.append('format modelu nie jest objęty decyzją')
        status = snap.get('status') if not reasons else 'blocked'
        can_restore = (exact is None and row['decision_status'] == 'revoked' and
                       reasons == ['decyzja dopuszczenia została cofnięta'])
        entries.append({
            'model_id': mid, 'repo_id': decision_repo, 'revision': revision,
            'status': status, 'admission_scope': scope if not reasons else [],
            'license_requirements': {
                'manifest_license': row['license'],
                'license_verified_required': True,
                'obligations': obligations,
            },
            'restrictions': restrictions,
            'license': row['license'],
            'technical_readiness': snap.get('technical_readiness', 'not_evaluated'),
            'technical_blockers': snap.get('technical_blockers', []),
            'block_reason': '; '.join(reasons) if reasons else None,
            'display_name': row['name'] or snap.get('display_name') or decision_repo,
            'decision_status': row['decision_status'],
            'can_restore': can_restore,
            'version_id': row['version_id'],
            'exact_artifact_pin': exact is not None,
        })
    return {'schema_version': 1, 'source': 'sqlite', 'models': entries}


def tournament_admission_blockers(entry: dict | None, *, model_id: int,
                                  repo_id: str | None, revision: str | None,
                                  license_name: str | None, license_verified: bool,
                                  tournament_format: str, version_id: int | None = None) -> list[str]:
    """Only an exact, active SQLite admission can qualify this model version."""
    if is_excluded_model_identity(source=f'https://huggingface.co/{repo_id}' if isinstance(repo_id, str) else '', metadata={'repo_id': repo_id}):
        return ['repozytorium modelu jest wyłączone z AI Chess Arena']
    if not isinstance(entry, dict):
        return ['brak decyzji dopuszczenia w bazie']
    reasons = []
    if entry.get('model_id') != model_id:
        reasons.append('niezgodny identyfikator dopuszczenia w bazie')
    if entry.get('exact_artifact_pin') is not True:
        reasons.append('Brak dokładnego przypięcia GGUF')
    elif version_id != entry['version_id']:
        reasons.append('wersja turnieju różni się od dokładnego przypięcia GGUF')
    if entry.get('decision_status') != 'admitted' or entry.get('status') not in {'eligible', 'restricted'}:
        reasons.append('model nie ma aktywnej, zgodnej decyzji dopuszczenia w bazie')
    if entry.get('block_reason'):
        reasons.append(entry['block_reason'])
    if tournament_format not in (entry.get('admission_scope') or []):
        reasons.append('model nie jest dopuszczony do tego formatu turnieju')
    if not isinstance(repo_id, str) or repo_id != entry.get('repo_id'):
        reasons.append('repozytorium różni się od dopuszczonego')
    if not isinstance(revision, str) or revision != entry.get('revision'):
        reasons.append('rewizja różni się od dopuszczonej')
    expected_license = (entry.get('license_requirements') or {}).get('manifest_license')
    if not isinstance(license_name, str) or license_name.casefold() != str(expected_license or '').casefold():
        reasons.append('licencja różni się od zatwierdzonej')
    if license_verified is not True:
        reasons.append('licencja nie została zatwierdzona')
    return reasons


def is_runtime_ready(entry: dict, *, license_verified: bool,
                     local_file_verified: bool, runtime_healthy: bool) -> bool:
    """Actual ability to run remains separate from admission."""
    return bool(isinstance(entry, dict) and entry.get('status') in {'eligible', 'restricted'}
                and entry.get('exact_artifact_pin') is True
                and entry.get('technical_readiness') == 'ready'
                and not entry.get('technical_blockers')
                and license_verified and local_file_verified and runtime_healthy)
