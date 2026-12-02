#!/usr/bin/env python3
"""GitHub history and gated proposal writer; no code or publication writes."""
import argparse
import json
import os
from pathlib import Path
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

import advisor
import advisor_integration as integration
import advisor_reorganization as reorganization
from contextlib import redirect_stdout
import shutil

REPO = advisor.REPO
BASE = "https://api.github.com"
ROOT_PATH = "/repos/" + REPO
WORKFLOW_REF = REPO + "/.github/workflows/docs-advisor.yml@refs/heads/main"
LABELS = {"docs-proposal", "docs-approved", "docs-rejected"}
MARKER = re.compile(r"<!-- docs-advisor-key: ("+advisor.KEY_PATTERN+r"); fingerprint: ([a-f0-9]{64}) -->")
PAGE_SIZE = 100
MAX_PAGES = 100
MAX_RESPONSE = 32_000_000
CURSOR = r"[A-Za-z0-9._~=-]{1,512}"
ALIASES = Path(__file__).with_name("advisor-issue-aliases.json")

require = advisor.require


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("Unexpected API redirect")


class GitHub:
    """Only fixed repository endpoints. No caller-supplied URLs or retries."""
    def __init__(self, token, allow_write=False, opener=None):
        require(type(token) is str and (not token or
                (len(token) <= 1024 and all(33 <= ord(c) <= 126 for c in token))), "Invalid token")
        self.token = token
        self.allow_write = allow_write
        self.opener = opener or urllib.request.build_opener(NoRedirect())

    def request(self, route, payload=None):
        if payload is None:
            allowed = (route == "/git/ref/heads/main" or
                       re.fullmatch(r"/issues\?state=all&sort=created&direction=asc&per_page=100&page=[1-9][0-9]{0,2}(?:&after=[A-Za-z0-9._~=-]{1,512})?", route) or
                       route in {"/labels/" + label for label in LABELS})
            require(allowed, "Unsupported read route")
        else:
            require(self.allow_write and route == "/issues", "Write forbidden")
        headers = {"Accept":"application/vnd.github+json", "X-GitHub-Api-Version":"2022-11-28",
                   "User-Agent":"AI-Chess-Arena-Documentation-Advisor"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        data = None
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=True).encode("ascii")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(BASE + ROOT_PATH + route, data=data, headers=headers,
                                         method="POST" if payload is not None else "GET")
        # Never output API error bodies, token, or transport exceptions.
        with self.opener.open(request, timeout=15) as response:
            require(response.status == (201 if payload is not None else 200), "Unexpected API status")
            raw = response.read(MAX_RESPONSE + 1)
            require(len(raw) <= MAX_RESPONSE, "API response limit")
            def pairs(items):
                obj = {}
                for k, v in items:
                    require(k not in obj, "Duplicate API JSON key")
                    obj[k] = v
                return obj
            return json.loads(raw, object_pairs_hook=pairs), response.headers.get("Link", "")

    def main(self):
        obj, _ = self.request("/git/ref/heads/main")
        require(obj["ref"] == "refs/heads/main" and obj["object"]["type"] == "commit"
                and advisor.matches(obj["object"]["sha"], r"[a-f0-9]{40}"), "Invalid main ref")
        return obj["object"]["sha"]

    def labels(self):
        for label in sorted(LABELS):
            data, _ = self.request("/labels/" + label)
            require(data["name"] == label, "Required label unavailable")

    def page(self, number, after=None):
        require(type(number) is int and 1 <= number <= MAX_PAGES, "Invalid page number")
        require(after is None or advisor.matches(after,CURSOR,512), "Invalid pagination cursor")
        route="/issues?state=all&sort=created&direction=asc&per_page=100&page="+str(number)
        if after is not None:
            # Validated opaque token, not a URL; never append arbitrary query text.
            route+="&after="+after
        return self.request(route)

    def create(self, payload):
        obj, _ = self.request("/issues", payload)
        # A lost/malformed POST response must stop the run, never retry.
        require(type(obj) is dict and "pull_request" not in obj and
                type(obj.get("number")) is int and obj["number"] > 0 and
                obj.get("state") == "open" and obj.get("title") == payload["title"] and
                obj.get("body") == payload["body"] and "docs-proposal" in issue_labels(obj),
                "Unconfirmed issue creation; reconcile on next run")
        return obj["number"]


def next_page(link, page):
    """Check pagination metadata, never follow server-provided URLs."""
    require(type(link) is str and len(link) <= 8192, "Invalid Link header")
    if not link:
        return None
    relations = {}
    for part in link.split(","):
        match = re.fullmatch(r'\s*<([^<>]+)>;\s*rel="(next|prev|first|last)"\s*', part)
        require(match is not None and match[2] not in relations, "Ambiguous pagination")
        url = urllib.parse.urlsplit(match[1])
        require(url.scheme == "https" and url.netloc == "api.github.com" and not url.fragment and
                (url.path == ROOT_PATH + "/issues" or re.fullmatch(r"/repositories/[0-9]+/issues",url.path)),
                "Unexpected pagination endpoint")
        query = urllib.parse.parse_qs(url.query, strict_parsing=True)
        require(set(query) <= {"state","sort","direction","per_page","page","after","before"} and
                all(len(v) == 1 for v in query.values()) and
                advisor.matches(query.get("page",[""])[0],r"[1-9][0-9]{0,2}"), "Invalid pagination query")
        for key,value in {"state":"all","sort":"created","direction":"asc","per_page":"100"}.items():
            require(key not in query or query[key] == [value], "Changed pagination filter")
        rel=match[2]
        require(("after" not in query or rel=="next") and ("before" not in query or rel=="prev"),
                "Unexpected cursor direction")
        for name in ("after","before"):
            require(name not in query or advisor.matches(query[name][0],CURSOR,512),"Invalid pagination cursor")
        relations[rel]=(int(query["page"][0]),query.get("after",[None])[0])
    nxt=relations.get("next")
    require(nxt is None or nxt[0]==page+1,"Nonsequential pagination")
    require("prev" not in relations or relations["prev"][0]==page-1,"Invalid previous page")
    require("last" not in relations or (relations["last"][0]>=page and
            ((relations["last"][0]>page)==(nxt is not None))),"Incomplete pagination metadata")
    return nxt


def issue_labels(row):
    labels = row.get("labels")
    require(type(labels) is list and len(labels) <= 1000, "Invalid issue labels")
    names = []
    for label in labels:
        require(type(label) is dict and type(label.get("name")) is str and len(label["name"]) <= 200,
                "Invalid issue label")
        names.append(label["name"])
    require(len(names) == len(set(names)), "Duplicate issue label")
    return set(names)


def load_aliases(raw, rules, reorg_rules=()):
    data = advisor.strict_json(raw)
    advisor.fields(data, "schema aliases")
    require(type(data["schema"]) is int and data["schema"] == 1, "Invalid history alias schema")
    keys = set(integration.identities(rules,reorg_rules))
    result = {}
    for row in advisor.array(data["aliases"],0,500):
        advisor.fields(row,"number key")
        n=row["number"]
        require(type(n) is int and 0<n<2**31 and n not in result and row["key"] in keys,
                "Invalid manual issue alias")
        result[n]=row["key"]
    return result


def normalized_title(title):
    return " ".join(title.casefold().split())


def history(api, rules, aliases, reorg_rules=()):
    """Enumerate all states and all labels, including manual/removed labels."""
    title_keys = {}
    identities_by_key=integration.identities(rules,reorg_rules)
    for key,rule in identities_by_key.items():
        for title in (rule["title"], "Docs proposal: "+rule["title"], "Propozycja: "+rule["title"]):
            title=normalized_title(title)
            require(title not in title_keys or title_keys[title]==key, "Ambiguous rule title")
            title_keys[title]=key
    numbers, issue_numbers, normalized = set(), set(), []
    page, expect_empty, cursor = 1, False, None
    seen_cursors=set()
    while True:
        require(page <= MAX_PAGES,"History page limit")
        rows, link = api.page(page,cursor)
        require(type(rows) is list and len(rows) <= PAGE_SIZE,"Invalid issue page")
        if expect_empty:
            require(not rows and not link,"Missing pagination link")
        nxt=next_page(link,page)
        require(rows or nxt is None,"Empty intermediate page")
        for row in rows:
            require(type(row) is dict and type(row.get("number")) is int and
                    0<row["number"]<2**31 and row["number"] not in numbers,"Duplicate/invalid issue number")
            n=row["number"]; numbers.add(n)
            if "pull_request" in row:
                require(type(row["pull_request"]) is dict and n not in aliases,"Invalid PR/issue alias")
                continue
            issue_numbers.add(n)
            labels=issue_labels(row)
            title,body=row.get("title"),row.get("body")
            require(type(title) is str and len(title)<=1024 and
                    (body is None or (type(body) is str and len(body)<=1_000_000)),"Invalid issue fields")
            body=body or ""
            matches=MARKER.findall(body)
            # Ignore ordinary mentions of the marker name in audit prose;
            # only actual marker-shaped comments are identity records.
            starts=len(re.findall(r"<!--\s*docs-advisor-key:",body))
            require(starts==len(matches) and len(matches)<=1,"Malformed or duplicate proposal marker")
            marker_key=matches[0][0] if matches else None
            title_key=title_keys.get(normalized_title(title))
            alias_key=aliases.get(n)
            identities={k for k in (marker_key,title_key,alias_key) if k is not None}
            require(len(identities)<=1,"Conflicting proposal identity")
            if not identities:
                require(not LABELS.intersection(labels),"Unidentified labeled proposal; manual review required")
                continue
            key=identities.pop()
            require(key in identities_by_key,"Unknown proposal identity; manual review required")
            state,reason=row.get("state"),row.get("state_reason")
            require(state in ("open","closed") and reason in (None,"completed","not_planned","reopened","duplicate"),
                    "Unknown issue state")
            approved,rejected="docs-approved" in labels,"docs-rejected" in labels
            decision=("ambiguous" if approved and rejected else "rejected" if rejected else
                      "approved" if approved else "pending")
            if not marker_key and decision!="rejected":
                decision="ambiguous"
            if reason=="duplicate":
                reason="not_planned"
            normalized.append({"key":key,"number":n,"fingerprint":matches[0][1] if matches else "0"*64,
                               "state":state,"state_reason":reason,"decision":decision})
        if nxt is not None:
            page,cursor=nxt
            if cursor is not None:
                require(cursor not in seen_cursors,"Repeated pagination cursor")
                seen_cursors.add(cursor)
        elif len(rows)==PAGE_SIZE:
            # At an exact page boundary, verify the next page is empty.
            expect_empty=True
            page+=1
            cursor=None
        else:
            break
    require(set(aliases)<=issue_numbers,"Missing reviewed manual issue alias")
    data={"schema":1,"complete":True,"issues":sorted(normalized,key=lambda r:r["key"])}
    result=advisor.load_history(json.dumps(data))
    return result, {"pages":page,"records":len(numbers),"issues":len(issue_numbers)}, tuple(sorted(numbers))


def stable_history(api,rules,aliases,reorg_rules=()):
    a=history(api,rules,aliases,reorg_rules)
    b=history(api,rules,aliases,reorg_rules)
    require(a==b,"Issue history changed during enumeration")
    return a


def context(env,sha,write):
    require(advisor.matches(sha,r"[a-f0-9]{40}") and env.get("GITHUB_ACTIONS")=="true"
            and env.get("GITHUB_REPOSITORY")==REPO and env.get("GITHUB_REF")=="refs/heads/main"
            and env.get("GITHUB_EVENT_NAME") in ("push","workflow_dispatch")
            and env.get("GITHUB_SHA")==sha and env.get("GITHUB_WORKFLOW_REF")==WORKFLOW_REF,
            "Untrusted workflow context")
    if write:
        require(env.get("ADVISOR_ISSUES_ENABLED")=="true","Issue writer disabled")
    require(bool(env.get("GH_TOKEN")),"Missing workflow token")


def current(api,sha):
    require(api.main()==sha,"Main changed; stop and review the current snapshot")


def payload(candidate,sha):
    require(candidate["status"]=="would-propose" and candidate["missing_evidence"]==0 and
            candidate["existing_issue"] is None,"Candidate is not eligible")
    # Render only trusted, validated rule fields and generated links.
    for value in [candidate["title"],candidate["reason"],candidate["limit"],*candidate["scope"]]:
        advisor.plain(value)
        require("@" not in value,"Mentions not allowed")
    key,digest=candidate["key"],candidate["fingerprint"]
    require(advisor.matches(key,r"docs-advisor:v1:[a-z0-9]+(?:-[a-z0-9]+)*",80)
            and advisor.matches(digest,r"[a-f0-9]{64}"),"Invalid identity")
    lines=[f"<!-- docs-advisor-key: {key}; fingerprint: {digest} -->",
           "## Propozycja do akceptacji", "", candidate["reason"], "",
           f"Main: {sha}", f"Rodzaj: {candidate['kind']}",
           f"Miejsce: {candidate['parent']} → {candidate['target']}", "", "### Zakres",
           *["- "+v for v in candidate["scope"]], "", "### Dowody kodu i testów"]
    for e in candidate["verified_evidence"]:
        advisor.path(e["path"])
        require(advisor.matches(e["symbol"],r"[A-Za-z_][A-Za-z0-9_]*",160)
                and e["url"]==f"https://github.com/{REPO}/blob/{sha}/{e['path']}","Invalid evidence link")
        lines.append("- "+e["symbol"]+": "+e["url"])
    lines.extend(["","### Mapa wpływu (propozycja)",*["- "+p for p in candidate["impact_proposal"]["paths"]],
                  "", "### Zakres publiczny (propozycja po akceptacji)",
                  *["- "+p for p in candidate["public_scope_proposal"]],"",candidate["limit"],"",
                  "Obecność kodu i testów nie oznacza aktywacji ani odbioru fizycznego.",
                  "Akceptacja właściciela: docs-approved i odrębna zgoda na rozpoczęcie etapu.",
                  "Odrzucenie: docs-rejected i zamknięcie. Nie powtarzać automatycznie.",
                  "Bez automatycznej implementacji, merge, publikacji lub wdrożenia."])
    body="\n".join(lines)+"\n"
    require(len(body)<=20_000 and not any(re.search(p,body,re.I) for p in advisor.public_scope.SENSITIVE),
            "Unsafe proposal body")
    return {"title":"Docs proposal: "+candidate["title"],"body":body,"labels":["docs-proposal"]}


def run(api,snapshot,rules,aliases,env,write=False,*,reorg_rules=(),inventory=None):
    """Separate analysis and writer; recompute from committed main, not artifacts."""
    context(env,snapshot.sha,write)
    current(api,snapshot.sha)
    hist,stats,_=stable_history(api,rules,aliases,reorg_rules)
    current(api,snapshot.sha)
    enabled=integration.enabled(env)
    def analyze(hist):
        return integration.combine(snapshot,rules,reorg_rules,hist,inventory,enabled)
    report=analyze(hist)
    report["history"]="github-api"
    report["history_stats"]=stats
    if not write:
        return report,[]
    api.labels()  # labels are provisioned separately; never create them here.
    initial=[c["key"] for c in report["candidates"] if c["status"]=="would-propose"]
    require(len(initial)<=advisor.LIMIT,"Proposal cap exceeded")
    created=[]
    for key in initial:
        context(env,snapshot.sha,True)
        current(api,snapshot.sha)
        fresh,_,_=stable_history(api,rules,aliases,reorg_rules)
        fresh_report=analyze(fresh)
        candidate=next(c for c in fresh_report["candidates"] if c["key"]==key)
        if candidate["status"]!="would-propose":
            continue
        if key.startswith(reorganization.PREFIX):
            require(integration.enabled(env),"Reorganization writer disabled")
            data=integration.payload(candidate,snapshot.sha)
        else:
            data=payload(candidate,snapshot.sha)
        current(api,snapshot.sha)
        created.append(api.create(data))
        # Verify the exact successful write before considering another issue.
        after,_,_=stable_history(api,rules,aliases,reorg_rules)
        require(key in after and after[key]["number"]==created[-1] and
                after[key]["fingerprint"]==candidate["fingerprint"],"Unconfirmed history after POST")
    return report,created


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref",required=True)
    parser.add_argument("--write",action="store_true")
    args=parser.parse_args()
    try:
        context(os.environ,args.ref,args.write)
        require(advisor.git(advisor.ROOT,"rev-parse","HEAD").decode().strip()==args.ref and
                advisor.git(advisor.ROOT,"rev-parse","--verify","refs/remotes/origin/main^{commit}").decode().strip()==args.ref,
                "Checkout is not exact main")
        snap=advisor.Snapshot(advisor.ROOT,args.ref)
        # Read policy directly from the trusted committed tree, not the
        # working tree or a report supplied by another job.
        rules=advisor.load_rules(snap.read("docs/book/advisor-rules.json"))
        reorg_rules=reorganization.load_rules(snap.read("docs/book/advisor-reorganization-rules.json"))
        aliases=load_aliases(snap.read("docs/book/advisor-issue-aliases.json"),rules,reorg_rules)
        mdbook=shutil.which("mdbook")
        require(mdbook is not None,"Pinned mdBook unavailable")
        parents,_,_=advisor.book(snap)
        require(reorganization.markers(snap,parents)==reorganization.GENERATORS,"Generator inventory changed")
        with redirect_stdout(sys.stderr):
            inventory=reorganization.render(snap,Path(mdbook))
        api=GitHub(os.environ["GH_TOKEN"],allow_write=args.write)
        report,created=run(api,snap,rules,aliases,os.environ,args.write,reorg_rules=reorg_rules,inventory=inventory)
        if args.write:
            print("### Documentation Advisor — writer\n\nConfirmed proposal issue numbers: "+
                  (", ".join("#"+str(n) for n in created) if created else "none"))
        else:
            print(advisor.summary(report))
        return 0
    except (ValueError,TypeError,KeyError,StopIteration,OSError,RuntimeError,urllib.error.URLError,
            RecursionError,advisor.subprocess.SubprocessError):
        print("Documentation Advisor: stopped; review required. No retry; reconcile any uncertain write.",
              file=sys.stderr)
        return 1


if __name__=="__main__":
    sys.exit(main())
