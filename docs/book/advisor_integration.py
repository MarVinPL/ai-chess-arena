"""Combine read-only v1/v2 analysis; all writes remain in the gated GitHub writer."""
import json
import re
import advisor
import advisor_reorganization as ar

require = advisor.require


def identities(legacy, reorg):
    result={advisor.PREFIX+r["domain"]:r for r in legacy}
    for r in reorg:
        require(r["key"] not in result, "Duplicate proposal identity")
        result[r["key"]]=r
    return result


def enabled(env):
    return env.get("ADVISOR_ISSUES_ENABLED")=="true" and env.get("ADVISOR_REORGANIZATION_ENABLED")=="true"


def suppression(row):
    if row["decision"]=="ambiguous":
        return "review-existing"
    if row["decision"]=="rejected" or row["state_reason"]=="not_planned":
        return "suppressed-rejected"
    return "suppressed-closed" if row["state"]=="closed" else "suppressed-existing"


def combine(snapshot, legacy, reorg, history, inventory, active):
    known=identities(legacy,reorg)
    require(set(history)<=set(known),"Unknown proposal identity")
    parents,_,coverage=advisor.book(snapshot)
    require(set(coverage)<=set(known),"Unknown coverage identity")
    legacy_history={k:r for k,r in history.items() if k.startswith(advisor.PREFIX)}
    report=advisor.analyze(snapshot,legacy,legacy_history)
    if not reorg:
        return report
    require(inventory is not None,"Missing rendered dependency inventory")
    anchors,edges=inventory
    extra=ar.assess(snapshot,reorg,anchors,edges,legacy,legacy_history,check_plan_conflicts=False)
    candidates=report["candidates"]+extra["candidates"]
    by_key={c["key"]:c for c in candidates}
    resources={advisor.PREFIX+r["domain"]:{r["parent"],r["target"],*r["aliases"]} for r in legacy}
    resources.update({c["key"]:set(c["resources"]) for c in extra["candidates"]})
    # Every existing open card reserves its known resources even when its
    # rule is now blocked, rejected or the v2 activation flag is off.
    opened={k for k,row in history.items() if row["state"]=="open"}
    for c in extra["candidates"]:
        k=c["key"]
        row=history.get(k)
        c["existing_issue"]=row["number"] if row else None
        c["changed_evidence"]=row["fingerprint"]!=c["fingerprint"] if row else None
        c["covered_by"]=coverage.get(k)
        if row:
            c["status"]=suppression(row)
        elif c["covered_by"]:
            c["status"]="covered-review"
        elif c["status"]=="review-only":
            c["status"]="would-propose" if active else "review-disabled"
    # Preserve v1 behavior when v2 is disabled; only actually existing v2
    # cards reserve resources. Closed rejected cards suppress equivalent
    # effects across keys, not unrelated changes sharing a parent.
    def effect(key):
        r=known[key]
        if key.startswith(advisor.PREFIX):
            return set(),{r["target"]} if r["kind"]=="subchapter" else set()
        return set(r["sources"])-set(r["targets"]),set(r["targets"])-set(parents)
    rejected={k for k,row in history.items()
              if row["decision"] in ("rejected","ambiguous") or row["state_reason"]=="not_planned"}
    for c in candidates:
        k=c["key"]
        conflicting=sorted(history[o]["number"] for o in opened-{k} if resources[k]&resources[o]
                           and (k.startswith(ar.PREFIX) or o.startswith(ar.PREFIX)))
        c["conflicting_issues"]=sorted(set(c.get("conflicting_issues",[])+conflicting))
        removed,added=effect(k)
        equivalent=[]
        for o in rejected-{k}:
            old_removed,old_added=effect(o)
            same_nav=(k.startswith(ar.PREFIX) and o.startswith(ar.PREFIX)
                      and known[k]["operation"]==known[o]["operation"]=="MOVE"
                      and set(known[k]["sources"])==set(known[o]["sources"])
                      and known[k]["navigation"]==known[o]["navigation"])
            if removed&old_removed or added&old_added or same_nav:
                equivalent.append(history[o]["number"])
        c["rejected_effect_issues"]=sorted(equivalent)
        if c["status"]=="would-propose" and (c["conflicting_issues"] or equivalent):
            c["status"]="blocked-conflict"
    # Evaluate competing eligible plans as a group before changing status.
    # Preserve historical v1/v1 ordering; never select a destructive winner.
    viable={c["key"] for c in candidates if c["status"]=="would-propose"}
    for c in candidates:
        k=c["key"]
        peers=sorted(o for o in viable-{k} if resources[k]&resources[o]
                     and (k.startswith(ar.PREFIX) or o.startswith(ar.PREFIX)))
        c["conflicting_plans"]=peers
        if k in viable and peers:
            c["status"]="blocked-conflict"
    remaining=advisor.LIMIT
    for c in candidates:
        if c["status"]=="would-propose":
            if remaining:
                remaining-=1
            else:
                c["status"]="review-limit"
    report["candidates"]=candidates
    report["reorganization"]={k:v for k,v in extra.items() if k!="candidates"}
    report["reorganization"]["write_gate_enabled"]=active
    report["reorganization"]["eligible_for_write"]=sum(c["status"]=="would-propose" for c in extra["candidates"])
    return report


def payload(candidate,sha):
    """Render a bounded review request from a freshly recomputed v2 candidate."""
    require(candidate["status"]=="would-propose" and not candidate["blockers"]
            and not candidate["conflicting_issues"] and not candidate["conflicting_plans"]
            and not candidate["rejected_effect_issues"] and candidate["existing_issue"] is None,
            "Ineligible reorganization")
    key,digest=candidate["key"],candidate["fingerprint"]
    require(advisor.matches(key,advisor.KEY_PATTERN,90) and key.startswith(ar.PREFIX)
            and advisor.matches(digest,r"[a-f0-9]{64}") and advisor.matches(sha,r"[a-f0-9]{40}"),
            "Invalid reorganization identity")
    for value in (candidate["title"],candidate["reason"]):
        advisor.plain(value)
        require("@" not in value,"Mentions not allowed")
    require(candidate["operation"] in ar.OPS and key.startswith(ar.PREFIX+candidate["operation"].lower()+":"),"Operation mismatch")
    for e in candidate["evidence"]:
        advisor.path(e["path"])
        require(e["url"]==f"https://github.com/{advisor.REPO}/blob/{sha}/{e['path']}"
                and advisor.matches(e["blob"],r"[a-f0-9]{40}"),"Invalid evidence")
    # Only controlled fields; never raw issue history or outside Markdown.
    fields=("operation","sources","targets","navigation","anchors","inbound","outside_markdown_reference_files",
            "target_blobs","generators","impact_patterns","public_scope_add","public_scope_remove_review",
            "evidence","routes","url_plan","map_plan","generator_plan","obligations")
    plan=json.dumps({k:candidate[k] for k in fields},ensure_ascii=False,sort_keys=True,indent=2)
    require(not any(c in plan for c in ("@",chr(96),"<",">")),"Unsafe proposal plan")
    fence=chr(96)*3
    body=f"<!-- docs-advisor-key: {key}; fingerprint: {digest} -->\n## Propozycja reorganizacji do akceptacji\n\n{candidate['reason']}\n\nMain: {sha}\n\n"
    body+="Plan do przeglądu (nie patch ani dowód przyszłego renderu):\n\n"+fence+"json\n"+plan+"\n"+fence+"\n\n"
    body+="Akceptacja właściciela: docs-approved i odrębna zgoda na rozpoczęcie etapu.\nOdrzucenie: docs-rejected i zamknięcie. Nie ponawiać automatycznie.\nBez automatycznej zmiany książki, usuwania rozdziałów, merge, publikacji lub wdrożenia.\n"
    require(len(body)<=20_000 and not any(re.search(p,body,re.I) for p in advisor.public_scope.SENSITIVE),"Unsafe proposal body")
    return {"title":"Docs proposal: "+candidate["title"],"body":body,"labels":["docs-proposal"]}
