"""#869 E2: register the pinned Qwen4 nord pack as its own league player.

Run on the VPS only with the owner's approval (#869 E4):

    python3 nord_model_registration.py --license apache-2.0 \
        --license-evidence https://huggingface.co/off-grid-ai/qwen4-35b-a3b-phone \
        --decision-reference "Issue #869" --confirm

It writes one league model, one version with runtime 'nord' and the pack
manifest digest, and the first audited admission through
model_admission.apply_decision. Nothing is downloaded. Repeating it is
refused, so an existing decision is never replaced silently.
"""
from __future__ import annotations

import argparse
from pathlib import Path
import json
import sqlite3
from datetime import datetime, timezone

import model_admission
import nord_pack_manifest as nord

DEFAULT_NAME = 'Qwen4-35B-A3B (nord)'
VERSION_KEY = 'nord-r13'


def register_nord_model(connection: sqlite3.Connection, *, license_name: str,
                        license_evidence: list[str], decision_reference: str,
                        name: str = DEFAULT_NAME) -> dict:
    """Insert model + version + first admission in ONE transaction."""
    if not isinstance(license_name, str) or not license_name.strip():
        raise ValueError('Wymagana licencja')
    if not license_evidence or not all(isinstance(u, str) and u.startswith('https://') for u in license_evidence):
        raise ValueError('Wymagany dowód licencji (adres https)')
    if not isinstance(decision_reference, str) or not decision_reference.strip():
        raise ValueError('Wymagane odniesienie decyzji')
    source = f'https://huggingface.co/{nord.REPO_ID}'
    metadata = {
        'repo_id': nord.REPO_ID, 'revision': nord.REVISION, 'source_path': nord.SOURCE_PATH,
        'pack_manifest_sha256': nord.MANIFEST_SHA256,
        'engine_source_commit': nord.ENGINE_SOURCE_COMMIT, 'engine': nord.RUNTIME,
    }
    now = datetime.now(timezone.utc).isoformat()
    connection.execute('BEGIN IMMEDIATE')
    try:
        if connection.execute('SELECT 1 FROM model_versions WHERE sha256=?',
                              (nord.MANIFEST_SHA256,)).fetchone():
            raise ValueError('Pakiet nord jest już zarejestrowany')
        model_id = connection.execute(
            "INSERT INTO league_models(name,format,active,created_at,notes) VALUES(?, 'PURE_AI', 1, ?, ?)",
            (name, now, 'Silnik nord, tylko telefon (#869)')).lastrowid
        version_id = connection.execute(
            '''INSERT INTO model_versions(model_id,version_key,filename,sha256,size_bytes,source,license,
               metadata_json,runtime,status,license_verified,created_at)
               VALUES(?,?,?,?,?,?,?,?,?,'catalogued',1,?)''',
            (model_id, VERSION_KEY, nord.SOURCE_PATH, nord.MANIFEST_SHA256, nord.TOTAL_BYTES, source,
             license_name.strip(), json.dumps(metadata, sort_keys=True), nord.RUNTIME, now)).lastrowid
        pin = nord.artifact_pin(version_id)
        evidence = {
            'model_id': model_id, 'repo_id': nord.REPO_ID, 'revision': nord.REVISION,
            'license': license_name.strip(), 'admission_scope': ['PURE_AI'], 'status': 'eligible',
            'artifact_pin': pin, 'decision_reference': decision_reference.strip(),
            'license_evidence': list(license_evidence), 'restrictions': [],
            'license_requirements': {'obligations': []},
        }
        decision = model_admission.apply_decision(
            connection, model_id=model_id, action='admit', confirm=True,
            reason='Pakiet nord r13 (#869)', version_id=version_id,
            artifact_pin=pin, owner_evidence=evidence)
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    return {'model_id': model_id, 'version_id': version_id, 'decision_id': decision['decision_id'],
            'sha256': nord.MANIFEST_SHA256}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--license', required=True)
    parser.add_argument('--license-evidence', action='append', required=True)
    parser.add_argument('--decision-reference', required=True)
    parser.add_argument('--name', default=DEFAULT_NAME)
    parser.add_argument('--confirm', action='store_true')
    args = parser.parse_args(argv)
    if not args.confirm:
        parser.error('Wymagane --confirm (zgoda właściciela)')
    import league
    from runtime_process_config import resolve_process_settings
    # Same DB selection as server.py: ARENA_DATABASE_PATH, else the code dir.
    league.DB, _, _ = resolve_process_settings(root=Path(league.__file__).resolve().parent)
    league.init()
    connection = league.connect()
    connection.isolation_level = None
    try:
        print(json.dumps(register_nord_model(
            connection, license_name=args.license, license_evidence=args.license_evidence,
            decision_reference=args.decision_reference, name=args.name)))
    finally:
        connection.close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
