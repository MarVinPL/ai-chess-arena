#!/usr/bin/env python3
"""Read-only, deterministic proposal triage; never executes application code."""
import argparse
import ast
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import impact
import public_scope

ROOT = Path(__file__).resolve().parents[2]
CATALOG = Path(__file__).with_name("advisor-rules.json")
REPO = "MarVinPL/ai-chess-arena"
PREFIX = "docs-advisor:v1:"
KEY_PATTERN = r"docs-advisor:(?:v1:|v2:(?:split|merge|move|remove):)[a-z0-9]+(?:-[a-z0-9]+)*"
SRC = "docs/book/src/"
MAX = 2_000_000
LIMIT = 3

def require(ok, message):
    if not ok:
        raise ValueError(message)

def strict_json(raw):
    def pairs(items):
        result = {}
        for k, v in items:
            require(k not in result, "Duplicate JSON key")
            result[k] = v
        return result
    require(len(raw) <= MAX, "Input too large")
    return json.loads(raw, object_pairs_hook=pairs)

def fields(v, names):
    require(type(v) is dict and set(v) == set(names.split()), "Unexpected fields")

def array(v, low, high):
    require(type(v) is list and low <= len(v) <= high, "Invalid list")
    return v

def matches(v, pattern, limit=240):
    return type(v) is str and len(v) <= limit and re.fullmatch(pattern, v) is not None

def plain(v, limit=500):
    require(type(v) is str and 0 < len(v) <= limit and v == v.strip()
            and all(c.isprintable() for c in v) and not any(c in v for c in "<>\x60[]{}")
            and not any(re.search(p, v, re.I) for p in public_scope.SENSITIVE), "Unsafe text")

def path(v, glob=False):
    require(matches(v, r"[A-Za-z0-9._/*-]+" if glob else r"[A-Za-z0-9._/-]+")
            and all(p not in ("", ".", "..") and (not p.startswith(".") or p == ".github")
                    for p in v.split("/")), "Unsafe path")

def chapter(v):
    require(matches(v, r"[a-z0-9-]+\.md", 100), "Invalid chapter")

def load_rules(raw):
    obj = strict_json(raw)
    fields(obj, "schema domains")
    require(type(obj["schema"]) is int and obj["schema"] == 1, "Invalid rule schema")
    rules = array(obj["domains"], 1, 100)
    domains, targets = set(), set()
    for r in rules:
        fields(r, "domain revision kind disposition title parent target aliases reason scope evidence impact limit")
        d = r["domain"]
        require(matches(d, r"[a-z0-9]+(?:-[a-z0-9]+)*", 64) and d not in domains, "Invalid domain")
        domains.add(d)
        require(type(r["revision"]) is int and 1 <= r["revision"] <= 9999, "Invalid revision")
        require(r["kind"] in ("extend", "subchapter") and r["disposition"] in ("propose", "review", "deferred"), "Invalid rule")
        for k in ("title", "reason", "limit"):
            plain(r[k])
        for item in array(r["scope"], 1, 8):
            plain(item, 240)
        chapter(r["parent"]); chapter(r["target"])
        require((r["parent"] == r["target"]) == (r["kind"] == "extend"), "Invalid parent/target")
        aliases = array(r["aliases"], 0, 10)
        for a in aliases:
            chapter(a)
        require(len(set(aliases)) == len(aliases) and not set(aliases).intersection([r["parent"],r["target"]]), "Invalid alias")
        if r["kind"] == "extend":
            require(not aliases, "Extend aliases not supported")
        else:
            require(not targets.intersection([r["target"], *aliases]), "Duplicate target")
            targets.update([r["target"], *aliases])
        seen, impl, tests = set(), set(), set()
        for e in array(r["evidence"], 3, 20):
            fields(e, "path symbol")
            p, s = e["path"], e["symbol"]
            path(p)
            require(matches(p,r"(?:(?:tests|tools|scripts)/)?[A-Za-z0-9_-]+\.py")
                    and matches(s,r"[A-Za-z_][A-Za-z0-9_]*",160), "Invalid evidence")
            require((p,s) not in seen, "Duplicate evidence")
            seen.add((p,s))
            (tests if p.startswith("tests/") else impl).add(p)
            if p.startswith("tests/"):
                require(s.startswith("test_"), "Invalid test evidence")
        require(len(impl)>=2 and len(tests)>=1,"Insufficient independent evidence")
        for p in array(r["impact"],1,20):
            path(p,True)
        require(len(set(r["impact"]))==len(r["impact"]),"Duplicate impact pattern")
    return sorted(rules,key=lambda r:r["domain"])

def git(root,*args):
    p=subprocess.run(["git","-C",str(root),*args],capture_output=True,timeout=20)
    require(p.returncode==0,"Git read failed")
    return p.stdout

def timestamp(value):
    require(matches(value,r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:Z|[+-]\d\d:\d\d)"),"Invalid timestamp")
    parsed=datetime.fromisoformat(value)
    require(parsed.utcoffset() is not None,"Missing timezone")
    return parsed.isoformat()

class Snapshot:
    def __init__(self,root,sha):
        require(matches(sha,r"[a-f0-9]{40}"),"Expected full SHA")
        require(git(root,"rev-parse","--verify",sha+"^{commit}").decode().strip()==sha,"Not exact commit")
        self.root,self.sha=root,sha
        raw=git(root,"ls-tree","-r","-z","-l","--full-tree",sha)
        require(len(raw)<=8_000_000 and raw.endswith(b"\0"),"Invalid tree")
        rows=raw[:-1].split(b"\0")
        require(len(rows)<=20_000,"Tree limit")
        self.entries,self.cache={},{}
        for row in rows:
            meta,p=row.split(b"\t",1)
            mode,kind,oid,size=meta.decode("ascii").split()
            p=p.decode("utf-8")
            require(p not in self.entries and matches(oid,r"[a-f0-9]{40}"),"Invalid tree entry")
            self.entries[p]=(mode,kind,oid,int(size) if size!="-" else None)
        self.timestamp=timestamp(git(root,"show","-s","--format=%cI",sha).decode().strip())

    def read(self,p):
        path(p)
        if p not in self.cache:
            require(p in self.entries,"Missing committed file")
            mode,kind,oid,size=self.entries[p]
            require(mode in ("100644","100755") and kind=="blob" and size is not None and 0<=size<=MAX,"Nonregular or oversized blob")
            value=git(self.root,"cat-file","blob",oid)
            require(len(value)==size,"Blob size mismatch")
            self.cache[p]=value
        return self.cache[p]

def book(s):
    scope=strict_json(s.read("docs/book/public-scope.json"))
    fields(scope,"schema files")
    require(type(scope["schema"]) is int and scope["schema"]==1,"Invalid scope schema")
    names=array(scope["files"],2,500)
    for n in names:
        if n!="SUMMARY.md":
            chapter(n)
    require(len(set(names))==len(names) and {"SUMMARY.md","wprowadzenie.md"}<=set(names),"Invalid scope")
    require(set(names)=={p[len(SRC):] for p in s.entries if p.startswith(SRC)},"Scope mismatch")
    parents,stack={},[]
    for line in s.read(SRC+"SUMMARY.md").decode().splitlines():
        if not line.strip() or re.fullmatch(r"# [^\r\n]+",line):
            continue
        m=re.fullmatch(r"( *)- \[[^\[\]\r\n]+\]\(\./([a-z0-9-]+\.md)\)",line)
        require(m and len(m[1])%4==0,"Unsupported SUMMARY")
        depth,n=len(m[1])//4,m[2]
        require(depth<=len(stack) and n not in parents,"Invalid hierarchy")
        stack=stack[:depth]
        parents[n]=stack[-1] if stack else None
        stack.append(n)
    require(set(parents)==set(names)-{"SUMMARY.md"},"SUMMARY mismatch")
    policy=impact.load_map(s.read(impact.MAP))
    require(all(c in parents for r in policy["rules"] for c in r["chapters"]),"Missing mapped chapter")
    coverage={}
    for n in parents:
        content=s.read(SRC+n).decode()
        require(content.strip(),"Empty chapter")
        marks=re.findall(r"^<!-- docs-advisor-covered: ("+KEY_PATTERN+r") -->$",content,re.M)
        require(content.count("docs-advisor-covered:")==len(marks),"Ambiguous coverage")
        for key in marks:
            require(key not in coverage,"Duplicate coverage")
            coverage[key]=n
    return parents,policy,coverage

def evidence_symbol(data,p,symbol):
    tree=ast.parse(data)
    definitions=[n for n in tree.body if isinstance(n,(ast.ClassDef,ast.FunctionDef,ast.AsyncFunctionDef))]
    if p.startswith("tests/"):
        funcs=(ast.FunctionDef,ast.AsyncFunctionDef)
        hits=[n for n in definitions if isinstance(n,funcs) and n.name==symbol]
        for cls in (n for n in definitions if isinstance(n,ast.ClassDef)):
            hits.extend(n for n in cls.body if isinstance(n,funcs) and n.name==symbol)
    else:
        hits=[n for n in definitions if n.name==symbol]
    return len(hits)==1

def load_history(raw):
    """Offline normalized fixture, not evidence of full API enumeration."""
    if raw is None:
        return None
    h=strict_json(raw)
    fields(h,"schema complete issues")
    require(type(h["schema"]) is int and h["schema"]==1 and h["complete"] is True,"Incomplete history")
    result,numbers={},set()
    for row in array(h["issues"],0,5000):
        fields(row,"key number fingerprint state state_reason decision")
        key=row["key"]
        require(matches(key,KEY_PATTERN,90) and key not in result,"Duplicate/invalid key")
        n=row["number"]
        require(type(n) is int and 0<n<2**31 and n not in numbers,"Duplicate/invalid number")
        numbers.add(n)
        require(matches(row["fingerprint"],r"[a-f0-9]{64}"),"Invalid fingerprint")
        require(row["state"] in ("open","closed") and row["state_reason"] in (None,"completed","not_planned","reopened")
                and row["decision"] in ("pending","approved","rejected","ambiguous"),"Invalid state")
        result[key]=row
    return result

def analyze(s,rules,history=None):
    parents,policy,coverage=book(s)
    out,remaining=[],LIMIT
    for r in rules:
        key=PREFIX+r["domain"]
        verified,missing=[],0
        for e in sorted(r["evidence"],key=lambda x:(x["path"],x["symbol"])):
            p,symbol=e["path"],e["symbol"]
            try:
                found=evidence_symbol(s.read(p),p,symbol)
            except (SyntaxError,UnicodeError,ValueError,RecursionError):
                found=False
            if found:
                verified.append({"path":p,"symbol":symbol,"blob":s.entries[p][2],
                                 "url":f"https://github.com/{REPO}/blob/{s.sha}/{p}"})
            else:
                missing+=1
        identity={"domain":r["domain"],"revision":r["revision"],"kind":r["kind"],"parent":r["parent"],"target":r["target"],
                  "evidence":[{k:e[k] for k in ("path","symbol","blob")} for e in verified]}
        digest=hashlib.sha256(json.dumps(identity,sort_keys=True,separators=(",",":"),ensure_ascii=True).encode()).hexdigest()
        existing=([n for n in [r["target"],*r["aliases"]] if n in parents] if r["kind"]=="subchapter" else [])
        covered=coverage.get(key) or (existing[0] if existing else None)
        row=history.get(key) if history is not None else None
        if row:
            if row["decision"]=="ambiguous":
                status="review-existing"
            elif row["decision"]=="rejected" or row["state_reason"]=="not_planned":
                status="suppressed-rejected"
            else:
                status="suppressed-closed" if row["state"]=="closed" else "suppressed-existing"
        elif covered:
            status="covered-review"
        elif r["disposition"]=="deferred":
            status="deferred"
        elif missing or r["parent"] not in parents or any(not any(impact.match(p,g) for p in s.entries) for g in r["impact"]):
            status="review-evidence"
        elif r["disposition"]=="review":
            status="review"
        elif history is None:
            status="candidate-history-unverified"
        elif remaining==0:
            status="review-limit"
        else:
            status="would-propose"
            remaining-=1
        out.append({**{k:r[k] for k in ("kind","title","parent","target","reason","scope","limit")},
                    "key":key,"status":status,"fingerprint":digest,"verified_evidence":verified,"missing_evidence":missing,
                    "covered_by":covered,"existing_issue":row["number"] if row else None,
                    "changed_evidence":row["fingerprint"]!=digest if row else None,
                    "impact_proposal":{"paths":r["impact"],"chapters":[r["target"]]},
                    "public_scope_proposal":[r["target"]] if r["kind"]=="subchapter" and not covered else []})
    return {"schema":1,"mode":"dry-run","source_sha":s.sha,"committer_timestamp":s.timestamp,
            "tracked_paths":len(s.entries),"chapters":len(parents),
            "unclassified_review_count":sum(not impact.classify(p,policy)[1] for p in s.entries),
            "history":"offline-fixture" if history is not None else "not-checked","proposal_limit":LIMIT,"candidates":out}

def summary(report):
    payload=json.dumps(report,indent=2,ensure_ascii=True).replace("\x60","\\u0060").replace("<","\\u003c").replace(">","\\u003e")
    fence=chr(96)*3
    return "### Documentation Advisor — dry-run\n\nOnly proposals for review. No issues, commits or publication. Code evidence is not runtime proof.\n\n"+fence+"json\n"+payload+"\n"+fence+"\n"

def read_limited(p):
    with p.open("rb") as f:
        data=f.read(MAX+1)
    require(len(data)<=MAX,"Input too large")
    return data

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref",required=True)
    parser.add_argument("--history",type=Path,help="Optional normalized offline fixture")
    parser.add_argument("--format",choices=("json","summary"),default="json")
    args=parser.parse_args()
    try:
        require(matches(args.ref,r"[a-f0-9]{40}"),"Expected full SHA")
        require(git(ROOT,"rev-parse","--verify","refs/remotes/origin/main^{commit}").decode().strip()==args.ref,
                "Source must equal fetched origin/main")
        report=analyze(Snapshot(ROOT,args.ref),load_rules(read_limited(CATALOG)),
                       load_history(read_limited(args.history) if args.history else None))
        print(summary(report) if args.format=="summary" else json.dumps(report,indent=2,ensure_ascii=True))
        return 0
    except (ValueError,KeyError,TypeError,UnicodeError,OSError,subprocess.SubprocessError,RecursionError):
        print("Documentation Advisor: invalid or unavailable input; review required. No actions taken.",file=sys.stderr)
        return 1

if __name__=="__main__":
    sys.exit(main())
