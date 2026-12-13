"""Read-only GitHub inventory adapter (#569, 6C); never executes producer code.

The explicit local trust catalog is reviewed independently of downloaded ZIPs.
Successful Actions logs alone cannot establish trust in arbitrary PR code.
Only the WWW producer is supported until #568 is accepted.
"""
from __future__ import annotations

import argparse
import json
import re
import resource
import subprocess
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from tools import visual_preview as vp
from tools import visual_preview_gallery as gallery
from tools import visual_preview_workflows as wf

REPO = vp.REPOSITORY
WORKFLOW = wf.SUCCESSOR_PATH
WORKFLOW_NAME = wf.SUCCESSOR_NAME
MAX_PAGES = 30
MAX_JSON = 8 * 1024 * 1024
MAX_LOG = 16 * 1024 * 1024
MAX_DOWNLOAD = 384 * 1024 * 1024
PREFIX = "visual-preview-"
STEPS = ("Verify live sandbox", "Resolve read-only WWW preview CI identity",
         "Capture and validate twelve actual WWW previews",
         "Store validated WWW preview candidate", "Record WWW preview receipt")
TRUST_FIELDS = {"capture", "source", "manifest_sha256"}
ROUTE = re.compile(
    r"(?:|branches/main|actions/workflows/(?:437666506|browser-e2e-v2\.yml)|"
    r"actions/workflows/(?:437666506|browser-e2e-v2\.yml)/runs\?status=(?:in_progress|queued|requested|waiting|pending)&per_page=100&page=1|"
    r"actions/artifacts\?per_page=100&page=[1-9][0-9]*|"
    r"actions/artifacts/[1-9][0-9]*(?:/zip)?|"
    r"actions/runs/[1-9][0-9]*/attempts/[1-9][0-9]*(?:/jobs\?per_page=100)?|"
    r"actions/jobs/[1-9][0-9]*/logs|pulls/[1-9][0-9]*|git/commits/[0-9a-f]{40}|"
    r"compare/[0-9a-f]{40}\.\.\.[0-9a-f]{40}|"
    r"contents/\.github/workflows/browser-e2e(?:-v2)?\.yml\?ref=[0-9a-f]{40})"
)


def bounded_get(route, limit, *, directory=None):
    """Fixed repository, GET only. Existing gh auth; no token in arguments/logs."""
    vp.require(isinstance(route, str) and ROUTE.fullmatch(route),
               "invalid GitHub route")
    def bound():
        resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))
    with tempfile.TemporaryFile(dir=directory) as output:
        try:
            subprocess.run(["gh", "api", "--method", "GET", "repos/" + REPO + ("/" + route if route else "")],
                           stdout=output, stderr=subprocess.DEVNULL, check=True,
                           timeout=45, preexec_fn=bound)
        except (OSError, subprocess.SubprocessError) as exc:
            raise vp.PreviewError("GitHub read failed; refusing incomplete evidence") from exc
        output.seek(0)
        data = output.read(limit+1)
        vp.require(0 < len(data) <= limit, "GitHub response exceeds bound")
        return data


class GitHub:
    def __init__(self, *, directory=None):
        self.directory = directory

    def _read(self, route, limit):
        if self.directory is None:
            return bounded_get(route, limit)
        return bounded_get(route, limit, directory=self.directory)

    def get(self, route):
        try:
            return json.loads(self._read(route, MAX_JSON).decode("utf-8"),
                              object_pairs_hook=vp._unique_pairs, parse_constant=vp._reject_constant)
        except (ValueError, UnicodeError, RecursionError) as exc:
            raise vp.PreviewError("invalid GitHub JSON") from exc

    def logs(self, job):
        return self._read(f"actions/jobs/{job}/logs", MAX_LOG).decode("utf-8", errors="strict")

    def archive(self, aid, size):
        return self._read(f"actions/artifacts/{aid}/zip", min(size+1, gallery.MAX_ARCHIVE))


def list_previews(api):
    """Enumerate all artifact pages, including unknown preview-prefixed records."""
    found, ids, total = [], set(), None
    for page in range(1, MAX_PAGES+1):
        data = api.get(f"actions/artifacts?per_page=100&page={page}")
        rows = data.get("artifacts")
        count = data.get("total_count")
        vp.require(type(rows) is list and type(count) is int and count >= 0
                   and len(rows) <= 100 and (total is None or total == count),
                   "inconsistent artifact listing")
        total = count
        for row in rows:
            aid, name = row.get("id"), row.get("name")
            vp.require(vp.positive(aid) and aid not in ids and isinstance(name, str),
                       "duplicate or invalid artifact listing")
            ids.add(aid)
            if name.startswith(PREFIX):
                found.append(row)
        if len(rows) < 100:
            vp.require(len(ids) == total, "incomplete artifact listing")
            vp.require(len(found) <= gallery.MAX_RECEIPTS, "too many preview candidates")
            return sorted(found, key=lambda a:a["id"])
    raise vp.PreviewError("artifact pagination bound exceeded")


def validate_catalog(catalog):
    fields = {"schema", "approved", "protected_artifact_ids", "replacement_artifact_id"}
    if "successor_workflow_id" in catalog:
        fields.add("successor_workflow_id")
        vp.require(wf.valid_successor(catalog["successor_workflow_id"]), "invalid approved successor ID")
    vp.fields(catalog, fields)
    rows = catalog["approved"]
    protected = catalog["protected_artifact_ids"]
    vp.require(type(catalog["schema"]) is int and catalog["schema"] == 1
               and type(rows) is list and len(rows) <= gallery.MAX_RECEIPTS
               and type(protected) is list and all(vp.positive(i) for i in protected)
               and len(protected) == len(set(protected))
               and (catalog["replacement_artifact_id"] is None
                    or vp.positive(catalog["replacement_artifact_id"])), "invalid trust catalog")
    approved = {}
    for row in rows:
        vp.fields(row, TRUST_FIELDS)
        c,s = row["capture"],row["source"]
        vp.validate_source_context(c,s)
        vp.require(c["platform"] == "www" and s["kind"] == "web-checkout"
                   and vp.valid_hex(row["manifest_sha256"], vp.DIGEST),
                   "unsupported or unpinned producer")
        name=vp.artifact_name(c)
        vp.require(name not in approved, "duplicate approved capture")
        approved[name]=row
    return approved


def link(aid, run):
    return f"https://github.com/{REPO}/actions/runs/{run}/artifacts/{aid}"


def exact_log(lines, prefix, expected):
    values=[line[len(prefix):] for line in lines if line.startswith(prefix)]
    vp.require(values == [expected], "missing, ambiguous or different log receipt: "+prefix)


def verify_logs(log, row, artifact, step_bounds):
    """Receipt lines must occur in the corresponding successful step interval."""
    lines = []
    for line in log.splitlines():
        # Raw GitHub job logs prefix each line with UTC timestamp, fractional seconds.
        match = re.fullmatch(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.\d+)?Z (.*)", line)
        if match:
            lines.append((vp.strict_time(match[1]+"Z"),match[2]))
    def inside(step):
        start,end=step_bounds[step]
        return [s for t,s in lines if start <= t <= end]
    c=row["capture"]
    pin=row["manifest_sha256"]
    capture_lines=inside(STEPS[2])
    exact_log(capture_lines,"  PREVIEW_HEAD_SHA: ",c["source_sha"])
    exact_log(capture_lines,"Visual Preview WWW: 12/12 PNG; manifest SHA-256 ",pin)
    vp.require("Sandbox PASS; Chromium "+c["runtime_version"] in capture_lines,
               "capture sandbox/version evidence differs")
    image_os, image_version=c["runner_image"].split("-",1)
    vp.require(any(s=="Image: "+image_os+" "+image_version for _,s in lines),
               "runner image evidence differs")
    archive_digest=artifact["digest"].removeprefix("sha256:")
    upload=inside(STEPS[3])
    exact_log(upload,"SHA256 digest of uploaded artifact is ",archive_digest)
    expected_final=f"Artifact {artifact['name']} successfully finalized. Artifact ID {artifact['id']}"
    vp.require(upload.count(expected_final)==1,"upload identity differs")
    receipt=inside(STEPS[4])
    for key,value in (("ARTIFACT_ID",str(artifact["id"])),("ARTIFACT_DIGEST",archive_digest),
                      ("ARTIFACT_URL",link(artifact["id"],c["run_id"])),("MANIFEST_DIGEST",pin)):
        exact_log(receipt,"  "+key+": ",value)


def verify_capacity_receipt(log, row, bounds, successor_id):
    start,end=bounds["Verify global storage capacity before WWW upload"]
    prefix="Visual Preview capacity gate PASS: "
    records=[]
    for line in log.splitlines():
        match=re.fullmatch(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.\d+)?Z (.*)",line)
        if match and start <= vp.strict_time(match[1]+"Z") <= end and match[2].startswith(prefix):
            records.append(json.loads(match[2][len(prefix):],object_pairs_hook=vp._unique_pairs,parse_constant=vp._reject_constant))
    vp.require(len(records)==1, "missing or ambiguous capacity receipt")
    r=records[0]; c=row["capture"]
    vp.require(r.get("schema")==1 and r.get("group")=="visual-preview-storage-v1"
               and r.get("successor_workflow_id")==successor_id
               and r.get("source_sha")==c["source_sha"] and r.get("run_id")==c["run_id"]
               and r.get("manifest_sha256")==row["manifest_sha256"]
               and type(r.get("verified_count")) is int and 0<=r["verified_count"]<gallery.LIMIT
               and r.get("deletion_authorized") is False
               and vp.valid_hex(r.get("observation_sha256"),vp.DIGEST)
               and vp.valid_hex(r.get("catalog_sha256"),vp.DIGEST),
               "capacity receipt differs")


def same_commit(api, sha):
    vp.require(vp.valid_hex(sha,vp.SHA),"invalid trusted commit SHA")
    data=api.get("git/commits/"+sha)
    vp.require(data.get("sha")==sha and vp.valid_hex(data.get("tree",{}).get("sha"),vp.SHA),
               "commit identity differs")
    return data


def verify_source(api, row, run, repository_id, main, path):
    c,s=row["capture"],row["source"]
    sha,workflow=s["source_sha"],s["workflow_sha"]
    source=same_commit(api,sha)
    wf=same_commit(api,workflow)
    event=run.get("event")
    if event=="pull_request":
        vp.require(vp.positive(c["pr"]),"missing reviewed PR")
        pr=api.get(f"pulls/{c['pr']}")
        head,base=pr.get("head",{}),pr.get("base",{})
        vp.require(pr.get("number")==c["pr"] and pr.get("merged") is True
                   and head.get("sha")==sha and head.get("repo",{}).get("id")==repository_id
                   and base.get("ref")=="main" and base.get("repo",{}).get("id")==repository_id,
                   "capture is not the exact reviewed merged PR")
        merged=same_commit(api,pr.get("merge_commit_sha"))
        vp.require(merged["tree"]["sha"]==source["tree"]["sha"],"merged tree differs from capture")
        parents=[p.get("sha") for p in wf.get("parents",[])]
        vp.require(len(parents)==2 and parents[1]==sha
                   and parents[0] in [p.get("sha") for p in merged.get("parents",[])],
                   "workflow merge revision differs")
        anchor=merged["sha"]
    else:
        vp.require(event=="workflow_dispatch" and c["pr"] is None
                   and run.get("head_branch")=="main" and workflow==sha,
                   "unapproved dispatch source")
        anchor=sha
    comparison=api.get(f"compare/{anchor}...{main}")
    vp.require(comparison.get("status") in ("identical","ahead")
               and comparison.get("behind_by")==0
               and comparison.get("merge_base_commit",{}).get("sha")==anchor,
               "approved source is not in current main")
    # Workflow content at the executed revision must equal the reviewed producer revision.
    route="contents/"+path+"?ref="
    a=api.get(route+sha); b=api.get(route+workflow)
    vp.require(a.get("path")==b.get("path")==path and a.get("type")==b.get("type")=="file"
               and vp.valid_hex(a.get("sha"),vp.SHA) and a["sha"]==b.get("sha"),
               "executed workflow bytes differ")


def authenticate(api, listed, row, repository_id, successor_id, main, now):
    c,s=row["capture"],row["source"]
    aid=listed["id"]; rid=c["run_id"]; attempt=c["run_attempt"]; jid=c["job_id"]
    artifact=api.get(f"actions/artifacts/{aid}")
    required=("id","name","digest","expired","created_at","expires_at","size_in_bytes","workflow_run")
    vp.require(all(artifact.get(k)==listed.get(k) for k in required)
               and artifact.get("id")==aid and artifact.get("name")==vp.artifact_name(c)
               and artifact.get("expired") is False
               and vp.positive(artifact.get("size_in_bytes"),gallery.MAX_ARCHIVE)
               and isinstance(artifact.get("digest"),str)
               and re.fullmatch("sha256:[0-9a-f]{64}",artifact["digest"]), "artifact identity differs")
    arun=artifact.get("workflow_run",{})
    vp.require(arun.get("id")==rid and arun.get("repository_id")==repository_id
               and arun.get("head_repository_id")==repository_id
               and arun.get("head_sha")==c["source_sha"],"artifact run differs")
    run=api.get(f"actions/runs/{rid}/attempts/{attempt}")
    legacy = run.get("workflow_id") == wf.LEGACY_ID
    if legacy:
        vp.require(wf.receipt_key(row, artifact) in wf.LEGACY_RECEIPTS,
                   "legacy capture is not independently accepted historical evidence")
        workflow_id, path = wf.LEGACY_ID, wf.LEGACY_PATH
    else:
        vp.require(wf.valid_successor(successor_id) and run.get("event") == "workflow_dispatch"
                   and attempt == 1 and c["pr"] is None, "unapproved successor capture")
        workflow_id, path = successor_id, wf.SUCCESSOR_PATH
    vp.require(run.get("id")==rid and run.get("run_attempt")==attempt
               and run.get("head_sha")==c["source_sha"] and run.get("path")==path
               and run.get("workflow_id")==workflow_id
               and run.get("repository",{}).get("id")==repository_id
               and run.get("head_repository",{}).get("id")==repository_id
               and run.get("status")=="completed" and run.get("conclusion")=="success",
               "run not successful or exact identity differs")
    jobs=api.get(f"actions/runs/{rid}/attempts/{attempt}/jobs?per_page=100")
    items=jobs.get("jobs")
    vp.require(type(items) is list and len(items)==jobs.get("total_count")<=100,
               "incomplete job inventory")
    matches=[j for j in items if j.get("name")=="Browser E2E"]
    vp.require(len(matches)==1,"missing/ambiguous browser job")
    job=matches[0]
    vp.require(job.get("id")==jid and job.get("run_id")==rid and job.get("run_attempt")==attempt
               and job.get("head_sha")==c["source_sha"] and job.get("status")=="completed"
               and job.get("conclusion")=="success" and job.get("labels")==["ubuntu-24.04"]
               and job.get("runner_group_name")=="GitHub Actions", "job identity differs")
    bounds={}
    for name in STEPS + (() if legacy else ("Verify global storage capacity before WWW upload",)):
        steps=[st for st in job.get("steps",[]) if st.get("name")==name]
        vp.require(len(steps)==1 and steps[0].get("conclusion")=="success"
                   and steps[0].get("status")=="completed","required step missing or failed")
        start,end=(vp.strict_time(steps[0][k]) for k in ("started_at","completed_at"))
        vp.require(vp.strict_time(job["started_at"])<=start<=end<=vp.strict_time(job["completed_at"]),
                   "step time outside job")
        bounds[name]=(start,end)
    created=vp.strict_time(c["created_at"])
    uploaded=vp.strict_time(artifact["created_at"])
    vp.require(bounds[STEPS[2]][0]<=created<=bounds[STEPS[2]][1]
               and bounds[STEPS[3]][0]<=uploaded<=bounds[STEPS[3]][1],
               "capture/upload time differs")
    verify_source(api,row,run,repository_id,main,path)
    logs=api.logs(jid)
    verify_logs(logs,row,artifact,bounds)
    if not legacy:
        verify_capacity_receipt(logs,row,bounds,successor_id)
    receipt=dict(schema=1,artifact_id=aid,artifact_name=artifact["name"],
                 archive_sha256=artifact["digest"][7:],archive_size=artifact["size_in_bytes"],
                 manifest_sha256=row["manifest_sha256"],artifact_created_at=artifact["created_at"],
                 artifact_expires_at=artifact["expires_at"],retention_days=7,capture=c,source=s)
    vp.require(now<gallery.validate_receipt(receipt,now),"artifact expired")
    return receipt


def collect(api, catalog, output, now):
    approved=validate_catalog(catalog)
    repo=api.get("")
    repository_id=repo.get("id")
    vp.require(repo.get("full_name")==REPO and repo.get("private") is False
               and repo.get("default_branch")=="main" and vp.positive(repository_id),"wrong repository")
    branch=api.get("branches/main")
    main=branch.get("commit",{}).get("sha")
    vp.require(branch.get("protected") is True and vp.valid_hex(main,vp.SHA),"protected main unavailable")
    successor_id=catalog.get("successor_workflow_id")
    registry=wf.registry(api,successor_id)
    output=Path(output)
    vp.require(output.parent.is_dir() and not output.exists() and not output.is_symlink(),
               "output already exists")
    listed=list_previews(api)
    receipts, unavailable, total=[],[],0
    with tempfile.TemporaryDirectory(prefix="github-preview-",dir=output.parent) as tmp:
        tmp=Path(tmp); archives=tmp/"archives";archives.mkdir(mode=0o700)
        seen=set()
        for a in listed:
            name,aid=a["name"],a["id"]
            row=approved.get(name)
            if a.get("expired") is True:
                unavailable.append(dict(artifact_id=aid,reason="EXPIRED"))
                continue
            if row is None:
                unavailable.append(dict(artifact_id=aid,reason="UNAPPROVED"))
                continue
            # A source validity window may end before GitHub removes the archive.
            # Do not download it or propose deletion.
            if (vp.strict_time(row["capture"]["created_at"]) + timedelta(days=7) <= now
                    or vp.strict_time(a["expires_at"]) <= now):
                unavailable.append(dict(artifact_id=aid,reason="EXPIRED"))
                continue
            vp.require(name not in seen,"duplicate approved series")
            seen.add(name)
            receipt=authenticate(api,a,row,repository_id,successor_id,main,now)
            total+=receipt["archive_size"]
            vp.require(total<=MAX_DOWNLOAD,"download budget exceeded")
            raw=api.archive(aid,receipt["archive_size"])
            vp.require(len(raw)==receipt["archive_size"]
                       and gallery.digest(raw)==receipt["archive_sha256"],"download hash differs")
            (archives/f"{aid}.zip").write_bytes(raw)
            receipts.append(receipt)
        # Compare full preview metadata, not just IDs; fail on concurrent changes.
        fresh_branch=api.get("branches/main")
        vp.require(list_previews(api)==listed and fresh_branch.get("protected") is True
                   and fresh_branch.get("commit",{}).get("sha")==main
                   and wf.registry(api,successor_id)==registry,
                   "inventory or trusted main changed; retry read-only")
        missing=sorted(set(approved)-{a["name"] for a in listed})
        inventory=dict(schema=1,complete=not unavailable and not missing,receipts=receipts,
                       protected_artifact_ids=catalog["protected_artifact_ids"],
                       replacement_artifact_id=catalog["replacement_artifact_id"])
        bundle=tmp/"gallery"
        plan=gallery.generate(inventory,archives,bundle,now,external_unavailable=unavailable, missing_approved=missing, github_receipts=True)
        report=dict(schema=1,repository=REPO,observed_main=main,observed_at=gallery.iso(now),
                    receipt_inventory=inventory,missing_approved_names=missing,unavailable=unavailable,
                    source_links=[link(r["artifact_id"],r["capture"]["run_id"]) for r in receipts],
                    local_gallery="index.html",deletion_authorized=False)
        (bundle/"github-receipts.json").write_text(json.dumps(report,indent=2,sort_keys=True)+"\n",encoding="utf-8")
        vp.require(not output.exists() and not output.is_symlink(),"output already exists")
        bundle.rename(output)
    return plan,report


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trust",type=Path,required=True,help="independently reviewed local trust catalog")
    parser.add_argument("--output",type=Path,required=True,help="new output directory")
    args=parser.parse_args()
    plan,report=collect(GitHub(),gallery.read_inventory(args.trust),args.output,datetime.now(timezone.utc))
    print(json.dumps({"gallery":str(args.output/"index.html"),"source_links":report["source_links"],
                      "retention":plan},sort_keys=True))


if __name__=="__main__":
    main()
