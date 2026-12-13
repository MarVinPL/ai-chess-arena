"""Trusted main-only pre-upload gate. GET only; never upload or delete.

GitHub workflow concurrency must cover this gate and the existing upload step.
Only cooperating publishers are covered. Old workflow reruns and external
writers must be excluded operationally before the activation flag is enabled.
"""
from __future__ import annotations

import argparse
import json
import os
import tempfile
from datetime import datetime, timezone, timedelta
from pathlib import Path

from tools import visual_preview as vp
from tools import visual_preview_gallery as gallery
from tools import visual_preview_github as gh
from tools import visual_preview_retention as retention
from tools import www_visual_preview as www
from tools import visual_preview_workflows as wf
from tools.android_release_fingerprint import canonical_digest

STATUSES = ("in_progress", "queued", "requested", "waiting", "pending")
GROUP = "visual-preview-storage-v1"


def context(api, env):
    sha = env.get("GITHUB_SHA")
    rid = www.positive_env(env, "GITHUB_RUN_ID")
    vp.require(env.get("PREVIEW_STORAGE_ENABLED") == "true"
               and env.get("GITHUB_REPOSITORY") == vp.REPOSITORY
               and env.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
               and env.get("GITHUB_REF") == "refs/heads/main"
               and env.get("GITHUB_WORKFLOW_REF") == vp.REPOSITORY+"/"+gh.WORKFLOW+"@refs/heads/main"
               and vp.valid_hex(sha, vp.SHA)
               and env.get("GITHUB_WORKFLOW_SHA") == sha
               and env.get("PREVIEW_HEAD_SHA") == sha
               and env.get("GITHUB_RUN_ATTEMPT") == "1"
               and env.get("GITHUB_JOB") == "browser-e2e",
               "preview writer is not an enabled first-attempt protected main dispatch")
    successor_id = wf.env_successor(env)
    wf.registry(api,successor_id,publishing=True)
    branch = api.get("branches/main")
    vp.require(branch.get("protected") is True and branch.get("commit",{}).get("sha") == sha,
               "protected main moved or unavailable")
    run = api.get(f"actions/runs/{rid}/attempts/1")
    vp.require(run.get("id") == rid and run.get("head_sha") == sha
               and run.get("run_attempt") == 1 and run.get("event") == "workflow_dispatch"
               and run.get("head_branch") == "main" and run.get("path") == gh.WORKFLOW
               and run.get("workflow_id") == successor_id and run.get("status") == "in_progress"
               and run.get("repository",{}).get("full_name") == vp.REPOSITORY
               and run.get("head_repository",{}).get("full_name") == vp.REPOSITORY,
               "current writer identity differs")
    return sha, rid, successor_id


def refuse_other_runs(api, rid):
    """Conservative migration check: refuse every other nonterminal Browser E2E run.

    Queued new publishers can cause a safe refusal too. This is not a remote
    lock and cannot rule out a legacy rerun starting after the last read.
    """
    seen = set()
    for status in STATUSES:
        old=api.get(f"actions/workflows/{wf.LEGACY_ID}/runs?status={status}&per_page=100&page=1")
        vp.require(type(old.get("total_count")) is int and old["total_count"] == 0
                   and old.get("workflow_runs")==[], "legacy workflow has nonterminal runs")
        data = api.get(f"actions/workflows/{gh.WORKFLOW_NAME}/runs?status={status}&per_page=100&page=1")
        rows = data.get("workflow_runs")
        vp.require(type(rows) is list and type(data.get("total_count")) is int
                   and len(rows) == data["total_count"] <= 100, "incomplete active writer listing")
        for run in rows:
            i = run.get("id")
            vp.require(vp.positive(i) and i not in seen and run.get("status") == status,
                       "ambiguous active writer listing")
            seen.add(i)
            vp.require(i == rid and status == "in_progress", "other Browser E2E run may write storage")
    vp.require(rid in seen, "current writer missing from active inventory")


def validate_candidate(api, root, bundle, metadata, env, now, workspace):
    """Verify the exact 12-image local producer output again before upload."""
    bundle, metadata = Path(bundle), Path(metadata)
    vp.require(bundle.is_dir() and not bundle.is_symlink(), "unsafe candidate directory")
    pin = env.get("PREVIEW_MANIFEST_SHA256")
    vp.require(vp.valid_hex(pin,vp.DIGEST), "missing producer manifest pin")
    _, digest, raw = vp.read_regular(bundle/"manifest.json",vp.MAX_MANIFEST,collect=True)
    vp.require(digest == pin, "candidate manifest pin differs")
    manifest = vp.load_manifest(raw)
    event = www.read_json(Path(env["GITHUB_EVENT_PATH"]))
    c, workflow = www.identity(env, event, www.read_json(metadata/"run.json"),
                               www.read_json(metadata/"jobs.json"))
    rid = c["run_id"]
    live_run = api.get(f"actions/runs/{rid}/attempts/1")
    live_jobs = api.get(f"actions/runs/{rid}/attempts/1/jobs?per_page=100")
    vp.require(www.identity(env,event,live_run,live_jobs)==(c,workflow),
               "candidate CI identity changed")
    job = next(j for j in live_jobs["jobs"] if j["id"]==c["job_id"])
    # Runtime/time are produced by reviewed capture code in this same job;
    # all identity fields and the checkout fingerprint are independently checked.
    c.update(created_at=manifest["created_at"],runtime_version=manifest["capture"]["runtime_version"])
    vp.require(max(now-timedelta(hours=1),vp.strict_time(job["started_at"])) <= vp.strict_time(c["created_at"]) <= now,
               "candidate not freshly captured in this run")
    s = dict.fromkeys(vp.SOURCE_FIELDS)
    s.update({k:c[k] for k in ("repository","platform","source_sha","version","run_id",
                              "run_attempt","job_id","pr")})
    s.update(kind="web-checkout",build_sha=c["source_sha"],workflow_sha=workflow,
             input_sha256=canonical_digest({"checkout":www.snapshot(root,c["source_sha"]),
                                            "runner_image":c["runner_image"],"chromium":c["runtime_version"]}))
    names={n for _,_,_,n in www.expected_images()}
    vp.require(set(os.listdir(bundle)) == names|{"manifest.json","SHA256SUMS"},
               "candidate is incomplete or contains extra files")
    vp.require(env.get("PREVIEW_ARTIFACT_NAME")==vp.artifact_name(c),"candidate name differs")
    with tempfile.TemporaryDirectory(prefix="candidate-",dir=workspace) as tmp:
        target=Path(tmp)
        for name in sorted(names|{"manifest.json"}):
            _,_,data=vp.read_regular(bundle/name,vp.MAX_MANIFEST if name=="manifest.json" else vp.MAX_PNG,collect=True)
            (target/name).write_bytes(data)
        verified,sums=vp.validate_downloaded_preview(target,capture=c,source=s,now=now,expected_manifest_sha256=pin)
        _,_,actual=vp.read_regular(bundle/"SHA256SUMS",gallery.MAX_SUMS,collect=True)
        vp.require(actual==sums.encode() and verified["retention_days"]==7
                   and {(i["scenario"],i["width"],i["height"],i["path"]) for i in verified["images"]}==set(www.expected_images()),
                   "candidate checksums/inventory/retention differ")
    return pin


def gate(api, catalog, root, bundle, metadata, workspace, env, *, clock=lambda:datetime.now(timezone.utc)):
    sha,rid,successor_id=context(api,env)
    vp.require(catalog.get("successor_workflow_id")==successor_id,"trust catalog successor ID differs")
    refuse_other_runs(api,rid)
    initial=retention.observe(api,catalog,workspace,clock())
    vp.require(initial["observed_main"]==sha,"initial inventory is not current main")
    # Refuse full/unverified storage before expensive candidate verification.
    retention.require_capacity(initial,initial,"www",clock())
    pin=validate_candidate(api,root,bundle,metadata,env,clock(),workspace)
    fresh=retention.observe(api,catalog,workspace,clock())
    proof=retention.require_capacity(initial,fresh,"www",clock())
    vp.require(validate_candidate(api,root,bundle,metadata,env,clock(),workspace)==pin,
               "candidate changed after inventory validation")
    vp.require(context(api,env)==(sha,rid,successor_id),"writer context changed")
    refuse_other_runs(api,rid)
    # A new candidate must not duplicate an existing run/job identity.
    vp.require(all(r["artifact_name"]!=env["PREVIEW_ARTIFACT_NAME"]
                   for r in fresh["receipt_inventory"]["receipts"]),"duplicate candidate")
    return {"schema":1,"group":GROUP,"source_sha":sha,"run_id":rid,
            "successor_workflow_id":successor_id,"manifest_sha256":pin,"observation_sha256":proof["observation_sha256"],
            "catalog_sha256":canonical_digest(catalog),"verified_count":len(
                [r for r in fresh["receipt_inventory"]["receipts"] if r["capture"]["platform"]=="www"]),
            "deletion_authorized":False}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle",type=Path)
    parser.add_argument("--metadata",type=Path)
    parser.add_argument("--preflight",action="store_true")
    args=parser.parse_args()
    # JSON is a dispatch input delivered as data, not interpolated into shell.
    raw=os.environ.get("PREVIEW_TRUST_JSON","")
    vp.require(0<len(raw.encode())<=65535,"missing or oversized independent trust catalog")
    catalog=json.loads(raw,object_pairs_hook=vp._unique_pairs,parse_constant=vp._reject_constant)
    if args.preflight:
        api=gh.GitHub()
        sha,rid,sid=context(api,os.environ)
        vp.require(catalog.get("successor_workflow_id")==sid,"trust catalog successor ID differs")
        gh.validate_catalog(catalog)
        refuse_other_runs(api,rid)
        print("Successor identity and legacy retirement preflight PASS")
        return
    vp.require(args.bundle is not None and args.metadata is not None,"bundle and metadata required")
    with tempfile.TemporaryDirectory(prefix="preview-gate-",dir=os.environ["RUNNER_TEMP"]) as tmp:
        result=gate(gh.GitHub(),catalog,Path(__file__).resolve().parents[1],args.bundle,args.metadata,Path(tmp),os.environ)
    print("Visual Preview capacity gate PASS: "+json.dumps(result,sort_keys=True))


if __name__=="__main__":
    main()
