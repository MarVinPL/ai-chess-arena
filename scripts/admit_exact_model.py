#!/usr/bin/env python3
"""Local administrative entrypoint. Never accepts evidence via HTTP.
The operator must independently verify the formal decision and license sources.
No automatic approval, downloads, schema creation or production default.
"""
import argparse
import hashlib
import json
import sqlite3
import sys
from pathlib import Path
from contextlib import closing

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from model_admission import apply_decision


def execute(db_path, evidence_path, *, expected_sha256, confirm=False):
    raw = Path(evidence_path).read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise ValueError('Evidence digest mismatch')
    evidence = json.loads(raw)
    pin = evidence['artifact_pin']
    uri = Path(db_path).resolve().as_uri() + '?mode=rw'
    with closing(sqlite3.connect(uri, uri=True, timeout=10)) as db:
        db.execute('BEGIN IMMEDIATE')
        try:
            if db.execute("SELECT 1 FROM tournaments WHERE status='running' LIMIT 1").fetchone():
                raise ValueError('Active tournament')
            result = apply_decision(db, model_id=evidence['model_id'], action='admit',
                confirm=True, version_id=pin['version_id'], artifact_pin=pin,
                owner_evidence=evidence, draft_pin=evidence.get('draft_pin'), reason='Formal owner evidence SHA256 ' + expected_sha256)
            if confirm is True:
                db.commit()
            else:
                db.rollback()
            return {**result, 'applied': confirm is True}
        except BaseException:
            db.rollback()
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', required=True)
    parser.add_argument('--evidence', required=True)
    parser.add_argument('--evidence-sha256', required=True)
    parser.add_argument('--apply', action='store_true',
                        help='Explicitly apply independently verified owner decision')
    args = parser.parse_args()
    print(json.dumps(execute(args.db, args.evidence,
        expected_sha256=args.evidence_sha256, confirm=args.apply), ensure_ascii=False))


if __name__ == '__main__':
    main()
