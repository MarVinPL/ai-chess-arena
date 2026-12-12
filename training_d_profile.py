"""Group-D fixture bootstrap and bounded static/domain accounting."""
from dataclasses import dataclass, field
import json
import re
import sqlite3

from training_backend import ContractError, _id, _int, _hex
import training_shared_resources as sr

SCHEMA=9
STATIC_SLOTS=4
STATIC_LOGICAL=512*1024
D_KINDS=frozenset(("PREPARE_GGUF","BENCHMARK","MAINTENANCE"))
DDL="""
CREATE TABLE league_models(id INTEGER PRIMARY KEY,name TEXT NOT NULL UNIQUE,active INTEGER NOT NULL,format TEXT NOT NULL);
CREATE TABLE model_versions(id INTEGER PRIMARY KEY,model_id INTEGER NOT NULL REFERENCES league_models(id),license TEXT NOT NULL,license_verified INTEGER NOT NULL,sha256 TEXT NOT NULL,size_bytes INTEGER NOT NULL,source TEXT NOT NULL,metadata_json TEXT NOT NULL CHECK(length(CAST(metadata_json AS BLOB))<=1536),draft_filename TEXT,draft_source_path TEXT,draft_sha256 TEXT,draft_size_bytes INTEGER,draft_download_url TEXT);
CREATE TABLE model_admission_decisions(model_id INTEGER PRIMARY KEY REFERENCES league_models(id),status TEXT NOT NULL,repo_id TEXT NOT NULL,revision TEXT NOT NULL,snapshot_json TEXT NOT NULL CHECK(length(CAST(snapshot_json AS BLOB))<=1536));
CREATE TABLE model_admission_history(id INTEGER PRIMARY KEY,model_id INTEGER NOT NULL REFERENCES league_models(id),event TEXT NOT NULL,repo_id TEXT NOT NULL,revision TEXT NOT NULL,snapshot_json TEXT NOT NULL CHECK(length(CAST(snapshot_json AS BLOB))<=1536));
CREATE INDEX d_admission_history_model ON model_admission_history(model_id,id);
CREATE TABLE d_idle(resource_id TEXT NOT NULL REFERENCES training_resources(resource_id),seq INTEGER NOT NULL CHECK(seq BETWEEN 1 AND 16),payload BLOB NOT NULL CHECK(length(payload)=1536),PRIMARY KEY(resource_id,seq));
CREATE TABLE d_history(resource_id TEXT NOT NULL REFERENCES training_resources(resource_id),generation INTEGER NOT NULL CHECK(generation BETWEEN 1 AND 8),request BLOB NOT NULL CHECK(length(request)=2048),seal BLOB NOT NULL CHECK(length(seal)=3072),terminal BLOB NOT NULL CHECK(length(terminal)=3072),PRIMARY KEY(resource_id,generation));
"""
_TABLES=("league_models","model_versions","model_admission_decisions","model_admission_history")
_WIDTH=(4,13,5,6)
_CAP=(8,16,8,32)
_STATIC=(*_TABLES,"d_idle")


def deny(code="D_PROFILE_HOLD"):
    raise ContractError(code)


def _ascii(v,maximum):
    return type(v) is str and 0<len(v)<=maximum and v.isascii() and all(32<=ord(c)<127 for c in v)


def _json(v,keys):
    if not _ascii(v,1536):deny()
    try:body=json.loads(v)
    except ValueError as exc:raise ContractError("D_PROFILE_HOLD") from exc
    try:
        if type(body) is not dict or set(body)!=set(keys) or v!=sr.canonical(body).decode():deny()
    except (ValueError,TypeError,RecursionError) as exc:raise ContractError("D_PROFILE_HOLD") from exc
    return body


def _repo(v):
    return _ascii(v,96) and re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+",v) and all(x not in (".","..") for x in v.split("/"))


def _catalogue(rows):
    if type(rows) is not tuple or len(rows)!=4:deny()
    for part,width,cap in zip(rows,_WIDTH,_CAP):
        if type(part) is not tuple or not 1<=len(part)<=cap or any(type(r) is not tuple or len(r)!=width or not _int(r[0],1) for r in part):deny()
        if [r[0] for r in part]!=sorted(set(r[0] for r in part)):deny()
    models,versions,decisions,history=rows
    mids={r[0] for r in models}
    for _,name,active,fmt in models:
        if not _ascii(name,96) or type(active) is not int or active not in (0,1) or fmt!="PURE_AI":deny()
    vmap={}
    for v,m,license,verified,sha,size,source,meta,*companion in versions:
        if (not _int(m,1) or m not in mids or not _ascii(license,64) or type(verified) is not int or verified not in (0,1)
                or not _hex(sha,64) or not _int(size,4,16*1024**3) or any(x is not None for x in companion)):deny()
        x=_json(meta,("repo_id","revision","source_path","download_url"))
        repo,rev,path=x["repo_id"],x["revision"],x["source_path"]
        if (not _repo(repo) or not _hex(rev,40) or not _ascii(path,186)
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,180}\.gguf",path)
                or source!="https://huggingface.co/"+repo
                or x["download_url"]!=source+"/resolve/"+rev+"/"+path):deny()
        vmap[v]=(m,repo,rev,path,sha,size,license)
    for part in (decisions,history):
        for row in part:
            m,status,repo,rev,snapshot=row if part is decisions else row[1:]
            if not _int(m,1) or m not in mids or status not in ("admitted","revoked") or not _repo(repo) or not _hex(rev,40):deny()
            x=_json(snapshot,("model_id","repo_id","revision","status","license","admission_scope","artifact_pin"))
            pin=x["artifact_pin"]
            if (not _int(x["model_id"],1) or x["model_id"]!=m or x["repo_id"]!=repo or x["revision"]!=rev
                    or x["status"] not in ("eligible","restricted") or x["admission_scope"]!=["PURE_AI"]
                    or not _ascii(x["license"],64) or type(pin) is not dict
                    or set(pin)!={"version_id","source_path","sha256","size_bytes"}
                    or not _int(pin["version_id"],1) or not _int(pin["size_bytes"],4,16*1024**3)
                    or vmap.get(pin["version_id"])!=(m,repo,rev,pin["source_path"],pin["sha256"],pin["size_bytes"],x["license"])):deny()
    return rows


@dataclass(frozen=True)
class DProfile:
    catalogue:tuple
    # (resource, producer id, key), exact one per configured local resource.
    producers:tuple=field(repr=False)


def normalize(profile,aliases,other_keys):
    if profile is None:return None
    if type(profile) is not DProfile:deny()
    rows=_catalogue(profile.catalogue)
    ps=profile.producers
    resources=sorted({r[2] for r in sr.alias_rows(aliases)})
    if type(ps) is not tuple or not resources or len(ps)!=len(resources):deny()
    keys=set(other_keys);names=set()
    for item in ps:
        if type(item) is not tuple or len(item)!=3:deny()
        r,p,k=item
        if not _id(r) or not _id(p) or type(k) is not bytes or len(k)!=32 or k in keys or p in names:deny()
        keys.add(k);names.add(p)
    if [p[0] for p in ps]!=resources:deny()
    return DProfile(rows,ps)


def pin(profile):
    return sr.hashed(sr.canonical([profile.catalogue,[(r,p,sr.hashed(k)) for r,p,k in profile.producers]]))


def _read_catalogue(db):
    result=[]
    # Closed SQL column names and byte limits checked before fetching rows.
    widths=({"name":96,"format":7},{"license":64,"sha256":64,"source":120,"metadata_json":1536,
        "draft_filename":0,"draft_source_path":0,"draft_sha256":0,"draft_download_url":0},
        {"status":8,"repo_id":96,"revision":40,"snapshot_json":1536},
        {"event":8,"repo_id":96,"revision":40,"snapshot_json":1536})
    for table,cap,columns in zip(_TABLES,_CAP,widths):
        # Limits before materialization, even on damaged fixture rows.
        if db.execute("SELECT count(*) FROM "+table).fetchone()[0]>cap:deny()
        if db.execute("SELECT 1 FROM "+table+" WHERE "+" OR ".join(
                "length(CAST("+col+" AS BLOB))>"+str(size) for col,size in columns.items())+" LIMIT 1").fetchone():deny()
        rows=tuple(db.execute("SELECT * FROM "+table+" ORDER BY 1"))
        result.append(rows)
    return _catalogue(tuple(result))


def initialize(db,profile):
    for table,width,rows in zip(_TABLES,_WIDTH,profile.catalogue):
        db.executemany("INSERT INTO "+table+" VALUES ("+",".join("?"*width)+")",rows)
    check_catalogue(db,profile)


def check_catalogue(db,profile):
    if _read_catalogue(db)!=profile.catalogue:deny("D_CATALOGUE_HOLD")


def resolve(db,profile,artifact):
    """Internal snapshot check only; not a grant or an executable receipt."""
    if not db.in_transaction or profile is None or not selected(db):deny()
    databases=db.execute("PRAGMA database_list").fetchall()
    # dbstat may initialize SQLite's internal empty temp schema. No ATTACH,
    # temporary tables or shadowing of authoritative source rows.
    if not databases or databases[0][0:2]!=(0,"main") or databases[1:] not in ([],[(1,"temp","")]):deny()
    if len(databases)==2 and db.execute("SELECT 1 FROM sqlite_temp_schema LIMIT 1").fetchone():deny()
    check_catalogue(db,profile)
    from model_allowlist import resolve_admitted_artifact,AllowlistError
    from remote_worker_resource_reservations import canonical_admission
    try:
        if (type(artifact) is not dict or set(artifact)!={"model_id","version_id","decision_id","repo_id","revision","source_path","sha256","size_bytes","license","scope"}
                or artifact["scope"]!="PURE_AI" or not all(_int(artifact[k],1) for k in ("model_id","version_id","decision_id"))
                or not _int(artifact["size_bytes"],4,16*1024**3) or not _repo(artifact["repo_id"])
                or not _hex(artifact["revision"],40) or not _hex(artifact["sha256"],64)
                or not _ascii(artifact["source_path"],186) or not _ascii(artifact["license"],64)):deny("D_ADMISSION_HOLD")
        expected=canonical_admission(artifact)
        if canonical_admission(resolve_admitted_artifact(db,model_id=artifact["model_id"],
                version_id=artifact["version_id"],scope=artifact["scope"]))!=expected:deny("D_ADMISSION_HOLD")
    except (AllowlistError,ValueError,TypeError,KeyError,sqlite3.Error) as exc:
        raise ContractError("D_ADMISSION_HOLD") from exc
    return True


def selected(db):
    version=db.execute("PRAGMA user_version").fetchone()
    if version==(10,):
        # E includes D only in the exact new schema; never interpret an
        # arbitrary version flag as a qualified D catalogue.
        from training_lifecycle import _schema_rows,_E_EXPECTED_SCHEMA
        if _schema_rows(db)!=_E_EXPECTED_SCHEMA:deny("FIXTURE_SCHEMA_OR_MAPPING")
        return True
    return version==(SCHEMA,)


def static_budget(db):
    n=db.execute("SELECT coalesce(sum(pgsize),0) FROM dbstat WHERE name IN (SELECT name FROM sqlite_master WHERE tbl_name IN ("+
        ",".join("?" for _ in _STATIC)+"))",_STATIC).fetchone()[0]
    # Static reserve includes three precharged D-history root pages.
    if not _int(n) or n+3*4096>STATIC_LOGICAL:deny("D_STORAGE_HOLD")
    return n+3*4096

def domain_budget(db):
    n=db.execute("SELECT count(*) FROM d_history").fetchone()[0]
    p=db.execute("SELECT coalesce(sum(pgsize),0) FROM dbstat WHERE name IN (SELECT name FROM sqlite_master WHERE tbl_name='d_history')").fetchone()[0]
    if not _int(n,0,30) or not _int(p) or p>(3+32*n)*4096:deny("D_STORAGE_HOLD")
    return n,p
