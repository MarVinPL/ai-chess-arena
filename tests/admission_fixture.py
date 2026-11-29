"""Explicit synthetic admission for isolated positive-path regression tests."""
import json
from urllib.parse import quote
import league

def pin_fixture_models():
    with league.connect() as db:
        rows=db.execute("""SELECT v.*,m.format FROM model_versions v JOIN league_models m ON m.id=v.model_id
            WHERE m.active=1 AND v.license_verified=1 AND v.sha256 IS NOT NULL AND v.size_bytes>=4
            AND v.filename IS NOT NULL AND NOT EXISTS
            (SELECT 1 FROM model_admission_decisions d WHERE d.model_id=m.id)
            ORDER BY v.id""").fetchall()
        for v in rows:
            if db.execute('SELECT 1 FROM model_admission_decisions WHERE model_id=?',(v['model_id'],)).fetchone():
                continue
            meta=json.loads(v['metadata_json'] or '{}')
            repo=meta.get('repo_id') or meta.get('repo') or (v['source'].removeprefix('https://huggingface.co/').strip('/') if v['source'].startswith('https://huggingface.co/') else f'fixture/model-{v["model_id"]}')
            rev=meta.get('revision') or 'a'*40
            path=meta.get('source_path') or v['filename']
            source=f'https://huggingface.co/{repo}'
            meta.update(repo_id=repo, revision=rev, source_path=path,
                        download_url=f'{source}/resolve/{rev}/{quote(path,safe="/")}')
            license_name=v['license'] or 'Apache-2.0'
            db.execute('UPDATE model_versions SET source=?,metadata_json=?,license=? WHERE id=?',
                (source,json.dumps(meta),license_name,v['id']))
            raw=json.dumps(dict(model_id=v['model_id'],repo_id=repo,revision=rev,status='eligible',
                license=license_name,admission_scope=[v['format']],artifact_pin=dict(version_id=v['id'],
                source_path=path,sha256=v['sha256'],size_bytes=v['size_bytes'])))
            if v['draft_filename']:
                snapshot=json.loads(raw)
                snapshot['draft_pin']=dict(source_path=v['draft_source_path'],sha256=v['draft_sha256'],size_bytes=v['draft_size_bytes'])
                db.execute('UPDATE model_versions SET draft_download_url=? WHERE id=?',(f'{source}/resolve/{rev}/{quote(v["draft_source_path"],safe="/")}',v['id']))
                raw=json.dumps(snapshot)
            db.execute("""INSERT INTO model_admission_decisions
                (model_id,status,actor,decided_at,reason,repo_id,revision,snapshot_json)
                VALUES(?,'admitted','arena','fixture','synthetic',?,?,?)""",(v['model_id'],repo,rev,raw))
            db.execute("""INSERT INTO model_admission_history
                (model_id,event,actor,occurred_at,reason,repo_id,revision,snapshot_json)
                VALUES(?,'admitted','arena','fixture','synthetic',?,?,?)""",(v['model_id'],repo,rev,raw))
