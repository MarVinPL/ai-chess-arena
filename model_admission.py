"""Auditable SQLite model admission decisions, the sole allowlist authority."""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

import model_allowlist

ACTOR = 'arena'
ELIGIBLE_LICENSE_STATES = {'verified_permissive', 'verified_restricted'}


def _now() -> str:
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())


def evaluate_candidates(*, connection: sqlite3.Connection | None = None,
                        allowlist=None, manifest=None):
    """Evaluate exact stored decisions. The production path reads SQLite only.

    Explicit fixture injection is retained for isolated regression tests.
    """
    if allowlist is None:
        if connection is None:
            raise ValueError('Wymagane połączenie z bazą SQLite')
        entries = model_allowlist.load_allowlist(connection)['models']
        return [{
            'model_id': item['model_id'], 'repo_id': item['repo_id'],
            'revision': item['revision'], 'status': item['status'],
            'admission_scope': item.get('admission_scope', []),
            'license': (item.get('license_requirements') or {}).get('manifest_license'),
            'technical_readiness': item.get('technical_readiness'),
            'restrictions': item.get('restrictions', []),
            'license_requirements': item.get('license_requirements', {}),
            'block_reason': item.get('block_reason'),
            'technical_blockers': item.get('technical_blockers', []),
            'blockers': [item['block_reason']] if item.get('block_reason') else (
                [] if item.get('status') in {'eligible', 'restricted'}
                else ['Model nie ma aktualnej decyzji dopuszczenia.']),
            'eligible': bool(item.get('status') in {'eligible', 'restricted'}
                             and not item.get('block_reason')),
            'can_restore': bool(item.get('can_restore')),
            'display_name': item.get('display_name') or item['repo_id'].rsplit('/', 1)[-1],
        } for item in entries]

    # Historical unit-test contract; never used by the service.
    manifest_by_id = {x['model_id']: x for x in (manifest or {}).get('models', [])}
    candidates = []
    for entry in allowlist.get('models', []):
        source = manifest_by_id.get(entry['model_id'])
        blockers = []
        if source is None:
            blockers.append('Brak wersji modelu w danych testowych.')
        else:
            if (source.get('repo_id'), source.get('revision')) != (entry.get('repo_id'), entry.get('revision')):
                blockers.append('Repozytorium lub rewizja nie zgadza się z wersją modelu.')
            if not all(source.get(key) for key in ('filename', 'sha256', 'size_bytes')):
                blockers.append('Brak kompletnego pliku GGUF.')
            if source.get('license_review_status') not in ELIGIBLE_LICENSE_STATES:
                blockers.append('Licencja bez zatwierdzenia.')
        if entry.get('status') not in {'eligible', 'restricted'}:
            blockers.append('Model bez decyzji dopuszczenia.')
        if not entry.get('admission_scope'):
            blockers.append('Brak zakresu dopuszczenia.')
        if entry.get('technical_readiness') != 'ready':
            blockers.append('Brak zatwierdzenia technicznego w fixture.')
        if entry.get('block_reason'):
            blockers.append(str(entry['block_reason']))
        candidates.append({
            'model_id': entry['model_id'], 'repo_id': entry['repo_id'],
            'revision': entry['revision'], 'status': entry['status'],
            'admission_scope': entry.get('admission_scope', []),
            'license': (entry.get('license_requirements') or {}).get('manifest_license'),
            'technical_readiness': entry.get('technical_readiness'),
            'block_reason': entry.get('block_reason'),
            'technical_blockers': entry.get('technical_blockers', []),
            'blockers': blockers, 'eligible': not blockers,
            'display_name': entry['repo_id'].rsplit('/', 1)[-1],
        })
    return candidates


def list_decisions(connection: sqlite3.Connection, *, allowlist=None, manifest=None):
    candidates = evaluate_candidates(connection=connection, allowlist=allowlist, manifest=manifest)
    current = {row['model_id']: dict(row) for row in connection.execute(
        'SELECT model_id,status,actor,decided_at,reason,repo_id,revision FROM model_admission_decisions'
    )}
    history = {}
    for row in connection.execute('''SELECT model_id,event,actor,occurred_at,reason,repo_id,revision
        FROM model_admission_history ORDER BY id'''):
        history.setdefault(row['model_id'], []).append(dict(row))
    for item in candidates:
        decision = current.get(item['model_id'])
        decision_matches_version = bool(decision and
            decision['repo_id'] == item['repo_id'] and decision['revision'] == item['revision'])
        if decision and not decision_matches_version:
            decision = dict(decision)
            decision['status'] = 'stale'
        item['decision'] = decision
        item['history'] = history.get(item['model_id'], [])
        item['can_admit'] = (item['eligible'] or item.get('can_restore', False)) and not (
            decision_matches_version and decision and decision['status'] == 'admitted')
        if allowlist is None and decision and decision['status'] == 'revoked':
            proposal = _restore_proposal(connection, item['model_id'])
            item['can_admit'] = proposal is not None
            if proposal is not None:
                item['restore_proposal'] = proposal
        item['can_revoke'] = bool(decision_matches_version and decision and decision['status'] == 'admitted')
    return candidates


def _fixture_apply_decision(connection: sqlite3.Connection, *, model_id: int, action: str,
                   confirm: bool, reason: str = '', actor: str = ACTOR,
                   allowlist=None, manifest=None):
    if confirm is not True:
        raise ValueError('Wymagane jawne potwierdzenie decyzji.')
    if action not in {'admit', 'revoke'}:
        raise ValueError('Nieznana operacja decyzji.')
    if actor != ACTOR:
        raise ValueError('Nieprawidłowy aktor audytu.')
    candidates = {item['model_id']: item for item in evaluate_candidates(
        connection=connection, allowlist=allowlist, manifest=manifest)}
    candidate = candidates.get(model_id)
    if candidate is None:
        raise ValueError('Model nie znajduje się na jawnej allowliście.')
    current = connection.execute(
        'SELECT status,repo_id,revision,snapshot_json FROM model_admission_decisions WHERE model_id=?', (model_id,)
    ).fetchone()
    if action == 'admit':
        if candidate['blockers'] and not candidate.get('can_restore'):
            raise ValueError('Nie można dopuścić modelu: ' + ' '.join(candidate['blockers']))
        if (current and current['status'] == 'admitted' and
                current['repo_id'] == candidate['repo_id'] and current['revision'] == candidate['revision']):
            raise ValueError('Model jest już dopuszczony do rejestru dla tej rewizji.')
        status, event = 'admitted', 'admitted'
    else:
        if (not current or current['status'] != 'admitted' or
                current['repo_id'] != candidate['repo_id'] or current['revision'] != candidate['revision']):
            raise ValueError('Model nie ma aktywnej decyzji dopuszczenia dla tej dokładnej rewizji.')
        if not isinstance(reason, str) or len(reason.strip()) < 3:
            raise ValueError('Podaj uzasadnienie wycofania (co najmniej 3 znaki).')
        status, event = 'revoked', 'revoked'
    now = _now()
    snapshot = json.dumps(candidate, ensure_ascii=False, sort_keys=True)
    if action == 'revoke':
        previous = model_allowlist._read_mapping(current['snapshot_json'], context='decyzja cofnięcia')
        if 'artifact_pin' in previous:
            snapshot = current['snapshot_json']
    connection.execute('''INSERT INTO model_admission_decisions
        (model_id,status,actor,decided_at,reason,repo_id,revision,snapshot_json)
        VALUES(?,?,?,?,?,?,?,?)
        ON CONFLICT(model_id) DO UPDATE SET status=excluded.status,actor=excluded.actor,
        decided_at=excluded.decided_at,reason=excluded.reason,repo_id=excluded.repo_id,
        revision=excluded.revision,snapshot_json=excluded.snapshot_json''',
        (model_id, status, actor, now, reason.strip(), candidate['repo_id'], candidate['revision'], snapshot))
    connection.execute('''INSERT INTO model_admission_history
        (model_id,event,actor,occurred_at,reason,repo_id,revision,snapshot_json)
        VALUES(?,?,?,?,?,?,?,?)''',
        (model_id, event, actor, now, reason.strip(), candidate['repo_id'], candidate['revision'], snapshot))
    return {'model_id': model_id, 'status': status, 'actor': actor, 'decided_at': now,
            'reason': reason.strip(), 'repo_id': candidate['repo_id'], 'revision': candidate['revision']}


def _restore_proposal(connection, model_id):
    """Offer only a previously audited exact artifact, never a catalogue guess."""
    row = connection.execute("""SELECT d.status,d.repo_id,d.revision,d.snapshot_json,
        h.id,h.event,h.repo_id,h.revision,h.snapshot_json
        FROM model_admission_decisions d JOIN model_admission_history h ON h.id=(
            SELECT MAX(id) FROM model_admission_history WHERE model_id=d.model_id)
        WHERE d.model_id=?""", (model_id,)).fetchone()
    if not row or row[0] != 'revoked' or row[5] != 'revoked' or tuple(row[1:4]) != tuple(row[6:9]):
        return None
    snapshot = model_allowlist._read_mapping(row[3], context='poprzednia decyzja')
    pin = snapshot.get('artifact_pin')
    if not isinstance(pin, dict) or type(pin.get('version_id')) is not int:
        return None
    return {'artifact_pin': pin, 'decision_id': row[4], **({'draft_pin': snapshot['draft_pin']} if 'draft_pin' in snapshot else {})}


def apply_decision(connection: sqlite3.Connection, *, model_id: int, action: str,
                   confirm: bool, reason: str = '', actor: str = ACTOR,
                   version_id=None, artifact_pin=None, expected_decision_id=None,
                   owner_evidence=None, draft_pin=None, allowlist=None, manifest=None):
    """Atomically admit an exact artifact using trusted owner evidence or restore a pin.

    A historical unpinned decision requires the evidence migration, not a new
    approval inferred from mutable catalogue metadata. Fixture injection is
    retained solely for old isolated unit tests. owner_evidence is an internal
    coordinator argument, never accepted from an HTTP request or catalogue.
    """
    if allowlist is not None:
        return _fixture_apply_decision(connection, model_id=model_id, action=action,
            confirm=confirm, reason=reason, actor=actor, allowlist=allowlist, manifest=manifest)
    if confirm is not True or actor != ACTOR or action not in ('admit', 'revoke'):
        raise ValueError('Wymagane jawne potwierdzenie prawidłowej decyzji')
    if type(model_id) is not int or model_id < 1:
        raise ValueError('Nieprawidłowy identyfikator modelu')
    if not isinstance(reason, str):
        raise ValueError('Nieprawidłowe uzasadnienie')
    owned = not connection.in_transaction
    if owned:
        connection.execute('BEGIN IMMEDIATE')
    connection.execute('SAVEPOINT exact_admission_write')
    try:
        row = connection.execute("""SELECT status,repo_id,revision,snapshot_json
            FROM model_admission_decisions WHERE model_id=?""", (model_id,)).fetchone()
        first = row is None
        if first:
            if action != 'admit' or expected_decision_id is not None:
                raise ValueError('Brak audytowanej decyzji dla modelu')
            if connection.execute('SELECT 1 FROM model_admission_history WHERE model_id=?',
                                  (model_id,)).fetchone():
                raise ValueError('Brak bieżącej decyzji mimo istniejącej historii')
            snapshot = _first_admission_snapshot(model_id, version_id, artifact_pin, owner_evidence)
            if draft_pin != snapshot.get('draft_pin'):
                raise ValueError('Wymagane jawne potwierdzenie draft_pin')
            repo, revision = snapshot['repo_id'], snapshot['revision']
            raw = json.dumps(snapshot, ensure_ascii=False, sort_keys=True)
            target = 'admitted'
        else:
            status, repo, revision, raw = tuple(row)
        if not first and owner_evidence is not None:
            raise ValueError('Dowód pierwszej decyzji nie zastępuje istniejącej historii')
        if not first and action == 'admit':
            proposal = _restore_proposal(connection, model_id)
            if (proposal is None or type(version_id) is not int or
                    type(expected_decision_id) is not int or
                    expected_decision_id != proposal['decision_id'] or
                    not isinstance(artifact_pin, dict) or
                    type(artifact_pin.get('version_id')) is not int or
                    type(artifact_pin.get('size_bytes')) is not int or
                    artifact_pin != proposal['artifact_pin'] or
                    version_id != artifact_pin['version_id'] or
                    draft_pin != proposal.get('draft_pin')):
                raise ValueError('Wymagane jawne potwierdzenie dokładnego audytowanego artefaktu')
            snapshot = model_allowlist._read_mapping(raw, context='decyzja')
            scopes = snapshot.get('admission_scope')
            if not isinstance(scopes, list) or not scopes:
                raise ValueError('Brak zatwierdzonego zakresu')
            target = 'admitted'
        elif not first:
            if status != 'admitted' or len(reason.strip()) < 3:
                raise ValueError('Brak aktywnej decyzji lub uzasadnienia cofnięcia')
            target = 'revoked'
        now = _now()
        if first:
            connection.execute("""INSERT INTO model_admission_decisions
                (model_id,status,actor,decided_at,reason,repo_id,revision,snapshot_json)
                VALUES(?,?,?,?,?,?,?,?)""",
                (model_id,target,actor,now,reason.strip(),repo,revision,raw))
        else:
            connection.execute("""UPDATE model_admission_decisions SET status=?,actor=?,
                decided_at=?,reason=? WHERE model_id=?""",
                (target,actor,now,reason.strip(),model_id))
        history_id = connection.execute("""INSERT INTO model_admission_history
            (model_id,event,actor,occurred_at,reason,repo_id,revision,snapshot_json)
            VALUES(?,?,?,?,?,?,?,?)""",
            (model_id,target,actor,now,reason.strip(),repo,revision,raw)).lastrowid
        if action == 'admit':
            # Validate the tentative exact decision with the existing resolver.
            # Nothing is visible outside the transaction until validation succeeds.
            scope = connection.execute('SELECT format FROM league_models WHERE id=?',(model_id,)).fetchone()
            if scope is None:
                raise ValueError('Brak modelu')
            approved = model_allowlist.resolve_admitted_artifact(connection,
                model_id=model_id, version_id=version_id, scope=scope[0])
            if approved['decision_id'] != history_id:
                raise ValueError('Niezgodna historia decyzji')
        if owned:
            connection.commit()
        else:
            connection.execute('RELEASE exact_admission_write')
        return {'model_id':model_id,'status':target,'actor':actor,'decided_at':now,
                'reason':reason.strip(),'repo_id':repo,'revision':revision,'decision_id':history_id}
    except BaseException:
        connection.execute('ROLLBACK TO exact_admission_write')
        connection.execute('RELEASE exact_admission_write')
        if owned:
            connection.rollback()
        raise


def _first_admission_snapshot(model_id, version_id, artifact_pin, evidence):
    """Validate a trusted, explicitly supplied formal decision, not a proposal.

    Caller is the trusted owner/coordinator boundary; this function does not
    verify external documents or turn review submissions into permissions.
    """
    if not isinstance(evidence, dict):
        raise ValueError('Brak formalnego dowodu właścicielskiego')
    required = {'model_id', 'repo_id', 'revision', 'license', 'admission_scope',
                'status', 'artifact_pin', 'decision_reference', 'license_evidence',
                'restrictions', 'license_requirements'}
    if not required <= set(evidence) or set(evidence) - required - {'draft_pin'}:
        raise ValueError('Niekompletny dowód dopuszczenia')
    if (type(evidence['model_id']) is not int or evidence['model_id'] != model_id
            or type(version_id) is not int or not isinstance(artifact_pin, dict)
            or set(artifact_pin) != {'version_id','source_path','sha256','size_bytes'}
            or type(artifact_pin['version_id']) is not int
            or type(artifact_pin['size_bytes']) is not int
            or version_id != artifact_pin['version_id']
            or artifact_pin != evidence['artifact_pin']):
        raise ValueError('Dowód nie dotyczy jawnie potwierdzonego artefaktu')
    if (not isinstance(evidence['decision_reference'], str)
            or not evidence['decision_reference'].strip()
            or not isinstance(evidence['license_evidence'], list)
            or not evidence['license_evidence']
            or not all(isinstance(x, str) and x.startswith('https://') for x in evidence['license_evidence'])
            or evidence['status'] not in ('eligible', 'restricted')
            or not isinstance(evidence['admission_scope'], list)
            or not evidence['admission_scope']
            or any(x not in ('PURE_AI', 'AI_ENGINE') for x in evidence['admission_scope'])
            or not isinstance(evidence['restrictions'], list)
            or not all(isinstance(x, str) and x.strip() for x in evidence['restrictions'])
            or not isinstance(evidence['license_requirements'], dict)):
        raise ValueError('Niekompletny formalny dowód lub zakres')
    requirements = evidence['license_requirements']
    obligations = requirements.get('obligations')
    if (not isinstance(obligations, list)
            or not all(isinstance(x, str) and x.strip() for x in obligations)
            or (evidence['status'] == 'restricted' and
                (not evidence['restrictions'] or not obligations))):
        raise ValueError('Brak warunków licencji')
    # Preserve the existing explicit age-gated exclusion from admission.
    if model_id == 6 or 'bielik' in str(evidence['repo_id']).casefold() and 'v3' in str(evidence['repo_id']).casefold():
        raise ValueError('Model objęty ograniczeniem wieku')
    return {**evidence, 'technical_readiness': 'not_evaluated'}
