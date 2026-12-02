#!/usr/bin/env python3
"""Read-only chapter reorganization triage. No writer, patch or deployment."""
import argparse
from contextlib import redirect_stdout
import hashlib
from html import unescape
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import tomllib
from urllib.parse import unquote, urlsplit

import advisor
import build
import public_scope

ROOT = advisor.ROOT
CATALOG = Path(__file__).with_name("advisor-reorganization-rules.json")
PREFIX = "docs-advisor:v2:"
OPS = {"SPLIT", "MERGE", "MOVE", "REMOVE"}
PAGES_HOST = "marvinpl.github.io"
PAGES_ROOT = "/ai-chess-arena/"
REQUIRED = {"wprowadzenie.md"}
OUTSIDE_MAX_FILES = 500
OUTSIDE_MAX_BYTES = 32_000_000
GENERATORS = {"remote-worker-message-limit": "api.md", "checkpoint-schema": "architektura.md",
              "worker-manifest-versions": "workery.md", "worker-ci-gates": "workery-platformy.md"}
require = advisor.require


def names(value, low=0, high=20):
    values = advisor.array(value, low, high)
    for name in values:
        advisor.chapter(name)
    require(len(set(values)) == len(values), "Duplicate chapter")
    return sorted(values)


def anchor(value):
    require(type(value) is str and 0 < len(value) <= 200 and
            all(c.isalnum() or c in "-_." for c in value), "Unsupported anchor")
    return value


def load_rules(raw):
    obj = advisor.strict_json(raw)
    advisor.fields(obj, "schema rules")
    require(type(obj["schema"]) is int and obj["schema"] == 1, "Invalid schema")
    keys, relations = set(), set()
    result = []
    for r in advisor.array(obj["rules"], 1, 100):
        advisor.fields(r, "id revision operation title reason sources targets navigation decision evidence reviewed_blobs routes url_plan map_plan generator_plan")
        op, ident = r["operation"], r["id"]
        require(op in OPS and advisor.matches(ident, r"[a-z0-9]+(?:-[a-z0-9]+)*", 64),
                "Invalid identity")
        key = PREFIX + op.lower() + ":" + ident
        require(key not in keys, "Duplicate rule key")
        keys.add(key)
        require(type(r["revision"]) is int and 1 <= r["revision"] <= 9999, "Invalid revision")
        advisor.plain(r["title"]); advisor.plain(r["reason"])
        src, dst = names(r["sources"], 1), names(r["targets"])
        require((op == "SPLIT" and len(src) == 1 and len(dst) >= 2) or
                (op == "MERGE" and len(src) >= 2 and len(dst) == 1) or
                (op == "MOVE" and len(src) == len(dst) == 1) or
                (op == "REMOVE" and len(src) == 1 and len(dst) <= 1 and src != dst),
                "Invalid operation cardinality")
        nav = r["navigation"]
        if op == "MOVE":
            advisor.fields(nav, "parent position")
            if nav["parent"] is not None:
                advisor.chapter(nav["parent"])
            require(nav["position"] in ("first-child", "last-child"), "Unsupported navigation")
        else:
            require(nav is None, "Unexpected navigation")
        relation = (op, tuple(src), tuple(dst), json.dumps(nav, sort_keys=True))
        require(relation not in relations, "Duplicate operation relation")
        relations.add(relation)
        require(r["decision"] in ("review", "replacement", "retired", "paused", "insufficient"), "Unknown evidence decision")
        ev = []
        for e in advisor.array(r["evidence"], 1, 30):
            advisor.fields(e, "path symbol")
            p, symbol = e["path"], e["symbol"]
            advisor.path(p)
            require(advisor.matches(p, r"docs/book/(?:src/[a-z0-9-]+|[a-zA-Z0-9_-]+)\.md") or
                    advisor.matches(p, r"(?:(?:tests|tools|scripts|docs/book)/)?[A-Za-z0-9_-]+\.py") or
                    advisor.matches(p, r"\.github/workflows/[a-zA-Z0-9_-]+\.yml") or
                    p == advisor.SRC + "SUMMARY.md", "Evidence location not allowed")
            if symbol is not None:
                require(p.endswith(".py") and advisor.matches(symbol, r"[A-Za-z_][A-Za-z0-9_]*", 160), "Bad AST symbol")
            ev.append(p)
        require(len(set(ev)) == len(ev), "Duplicate evidence path")
        pins = r["reviewed_blobs"]
        require(type(pins) is dict and set(pins) <= set(ev) | {advisor.SRC+n for n in src+dst},
                "Unreviewed pin location")
        require(all(advisor.matches(v, r"[a-f0-9]{40}") for v in pins.values()), "Invalid blob pin")
        seen = set()
        for row in advisor.array(r["routes"], 0, 1000):
            advisor.fields(row, "source anchor target target_anchor")
            require(row["source"] in src and row["target"] in dst, "Invalid anchor route")
            a = anchor(row["anchor"]); anchor(row["target_anchor"])
            require((row["source"], a) not in seen, "Duplicate anchor route")
            seen.add((row["source"], a))
        for field in ("url_plan", "map_plan", "generator_plan"):
            require(type(r[field]) is dict, "Invalid migration plan")
        require(set(r["url_plan"]) <= set(src) and
                all(x in ("retain", "legacy-url-review") for x in r["url_plan"].values()), "Invalid URL plan")
        require(set(r["map_plan"]) <= set(src), "Invalid map source")
        for chapters in r["map_plan"].values():
            require(set(names(chapters, 1)) <= set(dst), "Invalid map target")
        require(set(r["generator_plan"]) <= set(GENERATORS) and
                all(x in dst for x in r["generator_plan"].values()), "Invalid generator plan")
        result.append({**r, "key": key, "sources": src, "targets": dst})
    return sorted(result, key=lambda x: x["key"])


class Content(HTMLParser):
    """Read only the rendered chapter main element, not theme identifiers."""
    def __init__(self, value):
        super().__init__(convert_charrefs=True)
        self.active = False
        self.main_count = 0
        self.ids = set()
        self.links = []
        self.h1 = []
        self.feed(value)
        self.close()
        require(self.main_count == 1 and not self.active, "Invalid chapter main")

    def handle_starttag(self, tag, attrs):
        if tag == "main":
            require(not self.active, "Nested main")
            self.active = True
            self.main_count += 1
        if not self.active:
            return
        attrs = dict(attrs)
        if "id" in attrs:
            a = anchor(attrs["id"])
            require(a not in self.ids, "Duplicate content anchor")
            self.ids.add(a)
        if tag == "h1":
            require("id" in attrs, "Missing chapter heading anchor")
            self.h1.append(attrs["id"])
        if tag == "a" and "href" in attrs:
            self.links.append(attrs["href"])

    def handle_endtag(self, tag):
        if tag == "main":
            self.active = False


def local_destination(value, source, chapters):
    """Resolve rendered relative links and absolute links to our own Pages."""
    require(type(value) is str and len(value) <= 4096 and
            not any(ord(c) < 32 for c in value), "Malformed link")
    u = urlsplit(value)
    p = unquote(u.path)
    a = unquote(u.fragment)
    absolute_pages = False
    if u.scheme or u.netloc:
        if u.scheme in ("https", "http") and u.hostname == PAGES_HOST:
            require(p.startswith(PAGES_ROOT), "Unexpected own Pages URL")
            p = p[len(PAGES_ROOT):]
            absolute_pages = True
        else:
            require(u.scheme in ("http", "https", "mailto") and not (u.netloc and not u.scheme),
                    "Unsupported link scheme")
            return None
    require(not u.query and "\\" not in p and not p.startswith("/") and
            ".." not in p.split("/"), "Unsupported local destination")
    if p.startswith("./"):
        p = p[2:]
    if p in ("", "index.html"):
        target = source if not p and not absolute_pages else "wprowadzenie.md"
    elif p == "print.html":
        require(not a, "Print anchor requires review")
        return ("print.html", "")
    else:
        require(p.endswith((".html", ".md")) and "/" not in p, "Unknown local destination")
        target = p.rsplit(".", 1)[0] + ".md"
    require(target in chapters, "Missing local chapter")
    if a:
        anchor(a)
    return target, a


def rendered_inventory(site, chapters):
    public_scope.validate_site(site)
    expected = {n.removesuffix(".md") + ".html" for n in chapters}
    actual = {p.relative_to(site).as_posix() for p in site.rglob("*.html")}
    # mdBook 0.5.4 renders toc.html and 404.html as technical pages.
    require(expected | {"index.html", "print.html"} <= actual and
            actual <= expected | {"index.html", "print.html", "404.html", "toc.html"},
            "Unexpected rendered pages")
    pages = {}
    for n in sorted(chapters):
        p = site / (n.removesuffix(".md") + ".html")
        require(p.stat().st_size <= 8_000_000, "Oversized HTML")
        page = Content(p.read_text(encoding="utf-8"))
        require(len(page.h1) == 1, "Expected one chapter heading")
        pages[n] = page
    require(any(p.is_file() and p.stat().st_size > 0 for p in site.glob("searchindex*")), "Missing search")
    edges = set()
    for n, page in pages.items():
        for href in page.links:
            target = local_destination(href, n, chapters)
            if target:
                dst, a = target
                require(not a or (dst in pages and a in pages[dst].ids), "Missing rendered anchor")
                if dst != n or not a:
                    edges.add((n, dst, a))
    return {n: sorted(p.ids) for n, p in pages.items()}, sorted(edges)


def markers(snapshot, parents):
    result = {}
    pattern = r"^<!-- (BEGIN|END) generated: ([a-z0-9-]+) -->$"
    for n in parents:
        text = snapshot.read(advisor.SRC+n).decode()
        events = re.findall(pattern, text, re.M)
        require(text.count("<!-- BEGIN generated:") + text.count("<!-- END generated:") == len(events),
                "Invalid generated markers")
        require(len(events)%2 == 0, "Unpaired generated markers")
        for start, end in zip(events[::2],events[1::2]):
            require(start[0]=="BEGIN" and end==("END",start[1]) and start[1] not in result,
                    "Duplicate, nested or reversed generated block")
            result[start[1]]=n
    require(all(GENERATORS.get(k) == v for k, v in result.items()), "Unexpected generator location")
    return result


def descendants(parents, root):
    seen = {root}
    while True:
        extra = {n for n, p in parents.items() if p in seen} - seen
        if not extra:
            return seen
        seen.update(extra)


def evidence(snapshot, rule):
    verified = {}
    for e in rule["evidence"]:
        p = e["path"]
        try:
            raw = snapshot.read(p)
            if e["symbol"] is not None and not advisor.evidence_symbol(raw, p, e["symbol"]):
                continue
            verified[p] = snapshot.entries[p][2]
        except (ValueError, SyntaxError, UnicodeError, RecursionError):
            continue
    return verified


def outside_references(snapshot, chapters):
    """Bounded lexical inventory of committed Markdown, not a backlink crawler.

    Count possible references by known public chapter basename. Plain prose,
    examples and historical pinned links can match; review must distinguish
    them. Never return source filenames, link text, contents or raw URLs.
    """
    patterns = {n: re.compile(r"(?<![\w-])" + re.escape(n.removesuffix(".md")) +
                             r"\.(?:md|html)(?![\w-])", re.I) for n in sorted(chapters)}
    counts = dict.fromkeys(patterns, 0)
    scanned = skipped = attempted = total_bytes = 0
    for p, (mode, kind, oid, size) in sorted(snapshot.entries.items()):
        if p.startswith(advisor.SRC) or not p.lower().endswith((".md", ".markdown")):
            continue
        if (mode not in ("100644", "100755") or kind != "blob" or
                size is None or not 0 <= size <= advisor.MAX or
                attempted >= OUTSIDE_MAX_FILES or total_bytes+size > OUTSIDE_MAX_BYTES):
            skipped += 1
            continue
        attempted += 1
        total_bytes += size
        # The path is never executed, rendered, or disclosed. Snapshot.read
        # enforces the regular committed blob and conservative path grammar.
        try:
            content = snapshot.read(p).decode("utf-8")
        except (ValueError, UnicodeError):
            skipped += 1
            continue
        scanned += 1
        # Also recognize escaped/encoded filenames in reference definitions,
        # inline links, raw HTML hrefs and absolute URLs. No URL is fetched.
        normalized = unquote(unescape(content))
        for n, pattern in patterns.items():
            counts[n] += int(bool(pattern.search(content) or pattern.search(normalized)))
    return {"reference_files": counts, "scanned_files": scanned, "skipped_files": skipped,
            "read_bytes": total_bytes, "mode": "bounded-lexical-review",
            "limits": {"files": OUTSIDE_MAX_FILES, "bytes": OUTSIDE_MAX_BYTES,
                       "file_bytes": advisor.MAX}}


def assess(snapshot, rules, anchors, edges, legacy_rules=(), history=None, check_plan_conflicts=True):
    parents, policy, coverage = advisor.book(snapshot)
    require(set(anchors) == set(parents), "Inventory mismatch")
    generated = markers(snapshot, parents)
    outside = outside_references(snapshot, parents)
    known = {advisor.PREFIX+r["domain"]: set([r["parent"], r["target"], *r["aliases"]]) for r in legacy_rules}
    if history is not None:
        require(set(history) <= set(known), "Unknown legacy history identity")
    results = []
    for r in rules:
        src, dst = set(r["sources"]), set(r["targets"])
        removed = src-dst
        blockers, obligations = set(), set()
        verified = evidence(snapshot, r)
        if not src <= set(parents) or len(verified) != len(r["evidence"]):
            blockers.add("missing-source-or-evidence")
        if src & REQUIRED:
            blockers.add("protected-chapter")
        if r["decision"] in ("insufficient", "paused"):
            blockers.add("insufficient-or-paused")
        if r["operation"] in ("MERGE", "REMOVE") or removed:
            if r["decision"] not in ("replacement", "retired"):
                blockers.add("no-retirement-or-replacement-decision")
            expected = dict(verified)
            expected.update({advisor.SRC+n:snapshot.entries[advisor.SRC+n][2]
                             for n in src|dst if n in parents})
            if r["reviewed_blobs"] != expected:
                blockers.add("missing-or-stale-review-pins")
            ev = r["evidence"]
            if not (any(e["symbol"] and not e["path"].startswith("tests/") for e in ev)
                    and any(e["symbol"] and e["path"].startswith("tests/") for e in ev)
                    and any(e["path"].startswith("docs/book/") and not e["path"].startswith(advisor.SRC)
                            and e["path"].endswith(".md") for e in ev)):
                blockers.add("missing-independent-retirement-evidence")
        if r["operation"] == "MOVE":
            node = r["sources"][0]
            parent = r["navigation"]["parent"]
            subtree = descendants(parents, node)
            if parent is not None and (parent not in parents or parent in subtree):
                blockers.add("invalid-navigation-parent")
            if not removed and node in parents:
                siblings = [n for n,p in parents.items() if p==parent]
                if parents[node]==parent and siblings and node==siblings[0 if r["navigation"]["position"]=="first-child" else -1]:
                    blockers.add("no-navigation-change")
            if removed and len(subtree)>1:
                blockers.add("rename-subtree-review")
        else:
            subtree = set()
        for n in removed:
            if descendants(parents,n)-src:
                blockers.add("unmigrated-descendants")
        existing_targets = dst & set(parents)
        if r["operation"] == "SPLIT" and not dst-set(parents):
            blockers.add("missing-new-split-target")
        if r["operation"] == "SPLIT":
            for n in src:
                planned = {x["anchor"] for x in r["routes"] if x["source"] == n}
                if set(anchors.get(n, [])) - planned:
                    blockers.add("incomplete-split-anchor-plan")
                if any(n in row["chapters"] for row in policy["rules"]) and not (dst-src) <= set(r["map_plan"].get(n, [])):
                    blockers.add("missing-split-impact-plan")
            obligations.add("retain-old-anchors-even-if-content-moves")
        if r["operation"] == "MOVE" and removed and existing_targets:
            blockers.add("rename-target-already-exists")
        routes = {(x["source"],x["anchor"]):(x["target"],x["target_anchor"]) for x in r["routes"]}
        for (n,a),(target,b) in routes.items():
            if a not in anchors.get(n,[]) or (target in existing_targets and b not in anchors[target]):
                blockers.add("invalid-anchor-route")
        for n in removed:
            if set(anchors.get(n,[])) - {a for page,a in routes if page==n}:
                blockers.add("incomplete-anchor-migration")
            if r["url_plan"].get(n)!="legacy-url-review":
                blockers.add("missing-legacy-url-plan")
            else:
                obligations.add("separate-legacy-url-policy-and-render-review")
            mapped = any(n in row["chapters"] for row in policy["rules"])
            if mapped and not r["map_plan"].get(n):
                blockers.add("missing-impact-migration")
        for n in src & dst:
            if r["url_plan"].get(n) not in (None,"retain"):
                blockers.add("invalid-retained-url-plan")
        affected_generators = {k:v for k,v in generated.items() if v in src}
        for k,n in affected_generators.items():
            if n in removed and k not in r["generator_plan"]:
                blockers.add("missing-generator-migration")
            if n in removed or (k in r["generator_plan"] and r["generator_plan"][k]!=n):
                obligations.add("generator-and-regression-review")
        if set(r["generator_plan"])-set(affected_generators):
            blockers.add("unrelated-generator-plan")
        resources = src | dst | subtree
        if r["navigation"] and r["navigation"]["parent"]:
            resources.add(r["navigation"]["parent"])
        resources.update(parents[n] for n in src if n in parents and parents[n])
        conflicts = sorted(row["number"] for k,row in (history or {}).items()
                           if row["state"]=="open" and resources & known[k])
        if conflicts:
            blockers.add("legacy-open-conflict")
        inbound = [{"source":a,"target":b,"anchor":c} for a,b,c in edges if b in src]
        references = {n:outside["reference_files"].get(n,0) for n in sorted(src | (dst & set(parents)))}
        if any(references.values()):
            obligations.add("review-outside-markdown-references")
        if outside["skipped_files"]:
            blockers.add("incomplete-outside-markdown-inventory")
        affected_patterns = sorted({p for row in policy["rules"] if src.intersection(row["chapters"]) for p in row["paths"]})
        # The report deliberately emits no raw source/issue content.
        identity = {"key":r["key"],"revision":r["revision"],"sources":r["sources"],"targets":r["targets"],
                    "navigation":r["navigation"],"decision":r["decision"],"evidence":verified,
                    "source_blobs":{n:snapshot.entries[advisor.SRC+n][2] for n in sorted(src & set(parents))},
                    "target_blobs":{n:snapshot.entries[advisor.SRC+n][2] for n in sorted(dst & set(parents))},
                    "outside_reference_files":references,
                    "outside_skipped_files":outside["skipped_files"],
                    "routes":sorted(r["routes"],key=lambda x:(x["source"],x["anchor"])),
                    "url_plan":r["url_plan"],"map_plan":{k:sorted(v) for k,v in r["map_plan"].items()},"generator_plan":r["generator_plan"]}
        fp = hashlib.sha256(json.dumps(identity,sort_keys=True,ensure_ascii=True,separators=(",",":")).encode()).hexdigest()
        status = "blocked-conflict" if conflicts else "blocked-evidence" if blockers.intersection(
            {"insufficient-or-paused","no-retirement-or-replacement-decision","missing-or-stale-review-pins","missing-independent-retirement-evidence","missing-source-or-evidence"}) else "blocked-dependency" if blockers else "review-only"
        obligations.update(("owner-semantic-review","rebuild-and-check-search-print-anchors","review-summary-public-scope-impact-map",
                            "review-external-backlinks-and-unknown-link-forms"))
        results.append({"key":r["key"],"operation":r["operation"],"title":r["title"],"reason":r["reason"],
                        "status":status,"fingerprint":fp,"sources":r["sources"],"targets":r["targets"],
                        "navigation":r["navigation"],"blockers":sorted(blockers),"obligations":sorted(obligations),
                        "conflicting_issues":conflicts,"resources":sorted(resources),
                        "anchors":{n:anchors[n] for n in sorted(src & set(anchors))},
                        "inbound":inbound,"outside_markdown_reference_files":references,
                        "target_blobs":identity["target_blobs"],"generators":affected_generators,"impact_patterns":affected_patterns,
                        "public_scope_add":sorted(dst-set(parents)),"public_scope_remove_review":sorted(removed),
                        "evidence":[{"path":p,"blob":b,"url":f"https://github.com/{advisor.REPO}/blob/{snapshot.sha}/{p}"} for p,b in sorted(verified.items())],
                        "routes":identity["routes"],"url_plan":r["url_plan"],"map_plan":identity["map_plan"],"generator_plan":r["generator_plan"]})
    # Freeze eligibility before modifying any status. Invalid plans do not
    # reserve resources, but existing open v1 issues always do (above).
    viable = {a["key"] for a in results if a["status"]=="review-only"}
    for a in results:
        peers = sorted(b["key"] for b in results if b is not a and set(a["resources"]) & set(b["resources"]))
        a["overlapping_plans"] = peers
        a["conflicting_plans"] = [key for key in peers if key in viable]
        if check_plan_conflicts and a["key"] in viable and a["conflicting_plans"]:
            a["status"]="blocked-conflict"
    return {"schema":1,"mode":"review-only","source_sha":snapshot.sha,"chapters":len(parents),
            "rendered_anchors":sum(map(len,anchors.values())),"distinct_cross_page_links":len(edges),
            "history":"offline-fixture" if history is not None else "not-checked",
            "outside_markdown":{k:v for k,v in outside.items() if k!="reference_files"},
            "eligible_for_write":0,"candidates":results}


def render(snapshot, mdbook):
    """Render only validated, committed public sources in a temporary tree."""
    parents, _, _ = advisor.book(snapshot)
    lock = tomllib.loads(snapshot.read("docs/book/toolchain.toml").decode())
    require(lock["mdbook"]["version"]=="0.5.4", "Toolchain change requires review")
    require(subprocess.check_output([str(mdbook),"--version"],text=True,timeout=10).strip()=="mdbook v0.5.4",
            "Wrong mdBook version")
    with tempfile.TemporaryDirectory(prefix="arena-reorganization-") as t:
        root=Path(t)
        (root/"src").mkdir()
        for name in ("book.toml","public-scope.json"):
            (root/name).write_bytes(snapshot.read("docs/book/"+name))
        for n in ["SUMMARY.md",*parents]:
            (root/"src"/n).write_bytes(snapshot.read(advisor.SRC+n))
        public_scope.validate_sources(root)
        env={k:v for k,v in os.environ.items() if k in {"PATH","HOME","LANG","LC_ALL","LC_CTYPE","TZ","TMPDIR"}}
        subprocess.run([str(mdbook),"build",str(root)],check=True,timeout=60,env=env,capture_output=True)
        site=root/"book"
        build.check_links(site)
        printed=build.Page((site/"print.html").read_text(encoding="utf-8")).headings
        require(len(printed)==len(parents) and len({a for a,_ in printed})==len(parents),
                "Print headings mismatch")
        return rendered_inventory(site,parents)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref",required=True)
    parser.add_argument("--mdbook",required=True,type=Path)
    parser.add_argument("--history",type=Path,help="Normalized offline v1 history; never an API write")
    args=parser.parse_args()
    try:
        require(advisor.matches(args.ref,r"[a-f0-9]{40}") and
                advisor.git(ROOT,"rev-parse","--verify","refs/remotes/origin/main^{commit}").decode().strip()==args.ref,
                "Source must equal fetched origin/main")
        snap=advisor.Snapshot(ROOT,args.ref)
        parents,_,_=advisor.book(snap)
        require(markers(snap,parents)==GENERATORS,"Production generator inventory changed")
        rules=load_rules(advisor.read_limited(CATALOG))
        legacy=advisor.load_rules(snap.read("docs/book/advisor-rules.json"))
        hist=advisor.load_history(advisor.read_limited(args.history) if args.history else None)
        with redirect_stdout(sys.stderr):
            anchors,edges=render(snap,args.mdbook.resolve(strict=True))
        report=assess(snap,rules,anchors,edges,legacy,hist)
        print(json.dumps(report,indent=2,ensure_ascii=True))
        return 0
    except (ValueError,TypeError,KeyError,OSError,UnicodeError,subprocess.SubprocessError,RecursionError):
        print("Reorganization Advisor: invalid or unavailable input; review required. No actions taken.",file=sys.stderr)
        return 1


if __name__=="__main__":
    sys.exit(main())
