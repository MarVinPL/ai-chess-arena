"""Explicit synthetic exact admission in temporary assignment test databases."""
import json
import sqlite3
from contextlib import closing

FIXTURE_SELECTOR = dict(model_id=1, version_id=1, decision_id=1, scope="PURE_AI")


def seed_assignment_admission(path, digest):
    """Use only on a fresh synthetic DB; never infer or overwrite a decision."""
    repo, rev, filename = "fixture/assignment", "1" * 40, "model.gguf"
    source = f"https://huggingface.co/{repo}"
    metadata = dict(repo_id=repo, revision=rev, source_path=filename,
                    download_url=f"{source}/resolve/{rev}/{filename}")
    snapshot = json.dumps(dict(model_id=1, repo_id=repo, revision=rev,
        status="eligible", license="MIT", admission_scope=["PURE_AI"],
        artifact_pin=dict(version_id=1, source_path=filename, sha256=digest, size_bytes=4096)))
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            CREATE TABLE league_models(id INTEGER PRIMARY KEY,name TEXT,active INTEGER,format TEXT);
            CREATE TABLE model_versions(id INTEGER PRIMARY KEY,model_id INTEGER,license TEXT,
                license_verified INTEGER,filename TEXT,sha256 TEXT,size_bytes INTEGER,
                source TEXT,metadata_json TEXT);
            CREATE TABLE model_admission_decisions(model_id INTEGER PRIMARY KEY,status TEXT,
                repo_id TEXT,revision TEXT,snapshot_json TEXT);
            CREATE TABLE model_admission_history(id INTEGER PRIMARY KEY,model_id INTEGER,event TEXT,
                repo_id TEXT,revision TEXT,snapshot_json TEXT);
            INSERT INTO league_models VALUES(1,'Synthetic assignment',1,'PURE_AI');
        """)
        db.execute("INSERT INTO model_versions VALUES(1,1,'MIT',1,?,?,4096,?,?)",
                   (filename, digest, source, json.dumps(metadata)))
        db.execute("INSERT INTO model_admission_decisions VALUES(1,'admitted',?,?,?)",
                   (repo, rev, snapshot))
        db.execute("INSERT INTO model_admission_history VALUES(1,1,'admitted',?,?,?)",
                   (repo, rev, snapshot))
