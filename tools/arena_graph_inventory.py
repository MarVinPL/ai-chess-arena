"""AG-02.3: finite FIXTURE_ONLY inventory reducer, no transport or filesystem."""
from dataclasses import dataclass, field
from datetime import datetime
import hashlib
import json
import re
from time import monotonic

MODE = "FIXTURE_ONLY"
PLAN = "AG02-FIXTURE-V1"
PROFILE = "AG02-BOUNDED-V1"
REPO_NAME = "MarVinPL/ai-chess-arena"
SAFE_INT = 2**53 - 1
MAX_SCOPES, MAX_ENVELOPES, MAX_ATTEMPTS = 4096, 8192, 12000
MAX_RECORDS, MAX_BYTES, MAX_MANIFEST, MAX_ENVELOPE = 50000, 32000000, 8000000, 2000000
MAX_TICK_MS, DEADLINE_SECONDS = 60000, 20
MAX_PAGES, PER_PAGE, MAX_PAGE_ATTEMPTS, FILES_LIMIT = 100, 100, 3, 3000
ROOT_OPS = ("E01", "E02", "E03", "E08")
NODE_OPS = ("E04", "E05", "E06", "E07", "E09", "E10", "E11", "E12", "E13", "E14")
LIST_OPS = frozenset(("E02", "E03", "E06", "E07", "E08", "E09", "E10", "E11", "E12", "E13"))
PROJECTION_ERRORS = frozenset(("JSON_INVALID", "LINK_DENIED", "PAGE_SIZE_INVALID",
                               "EMPTY_PAGE_WITH_NEXT", "PAGE_LIMIT", "FILES_LIMIT"))
RESULT_CODES = PROJECTION_ERRORS | frozenset(("OK", "HTTP_DENIED", "REDIRECT_DENIED",
                                              "RETRY_LIMIT", "TIMEOUT", "FIXTURE_MISSING",
                                              "STATUS_INVALID"))


class Denied(ValueError):
    """Fixed diagnostic only; the input is never attached."""


def fail(code):
    raise Denied(code) from None


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def fingerprint(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            fail("INVALID_JSON")
        result[key] = value
    return result


def invalid_number(_):
    fail("INVALID_JSON")


def parse(raw, limit, code):
    if type(raw) is not bytes or len(raw) > limit:
        fail(code)
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs,
                           parse_constant=invalid_number, parse_float=invalid_number)
        if canonical(value) != raw:
            fail(code)
        return value
    except (ValueError, UnicodeError, RecursionError, OverflowError):
        fail(code)


def fields(value, expected, code):
    if type(value) is not dict or set(value) != set(expected.split()):
        fail(code)


def positive(value):
    return type(value) is int and 1 <= value <= SAFE_INT


def token(value, pattern):
    return type(value) is str and re.fullmatch(pattern, value) is not None


def timestamp(value):
    if not token(value, r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z"):
        fail("INVALID_RECORD")
    try:
        datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        fail("INVALID_RECORD")


def repo(value, code):
    fields(value, "id full_name", code)
    if not positive(value["id"]) or value["full_name"] != REPO_NAME:
        fail(code)


def node_ref(value):
    fields(value, "repo_id number", "INVALID_RECORD")
    if not positive(value["repo_id"]) or not positive(value["number"]):
        fail("INVALID_RECORD")
    return value["repo_id"], value["number"]


def filename(value):
    return (token(value, r"[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*")
            and len(value) <= 256 and all(part not in (".", "..") for part in value.split("/")))


def record_key(op, row, scope, repository):
    """Closed synthetic projections. No raw text, paths or URL authority."""
    code = "INVALID_RECORD"
    if op == "E01":
        repo(row, code)
        if row != repository:
            fail(code)
        return ("repo", row["id"])
    if op in ("E02", "E04", "E03", "E05"):
        issue = op in ("E02", "E04")
        flag = "is_pr" if issue else "draft"
        fields(row, "id number state updated_at " + flag, code)
        if (not positive(row["id"]) or not positive(row["number"])
                or row["state"] not in ("open", "closed") or type(row[flag]) is not bool
                or (scope[1] is not None and row["number"] != scope[1])):
            fail(code)
        timestamp(row["updated_at"])
        return ("issue_view" if issue else "pull_view", row["number"])
    if op in ("E06", "E07"):
        fields(row, "id updated_at" if op == "E06" else "id event created_at target", code)
        if not positive(row["id"]):
            fail(code)
        if op == "E06":
            timestamp(row["updated_at"])
            return ("comment", row["id"])
        timestamp(row["created_at"])
        if not token(row["event"], r"[a-z][a-z0-9_-]{0,63}"):
            fail(code)
        if row["target"] is not None:
            node_ref(row["target"])
        return ("timeline", row["id"])
    if op in ("E08", "E09"):
        fields(row, "id name color", code)
        if (not positive(row["id"]) or not token(row["name"], r"[A-Za-z0-9 _./:-]{1,80}")
                or not token(row["color"], r"[0-9a-f]{6}")):
            fail(code)
        return ("label", row["id"])
    if op in ("E10", "E11", "E12", "E14"):
        fields(row, "target", code)
        return ("ref", *node_ref(row["target"]))
    if op == "E13":
        fields(row, "filename status blob_sha previous_filename", code)
        if (not filename(row["filename"]) or row["status"] not in
                ("added", "removed", "modified", "renamed", "copied", "changed", "unchanged")
                or not token(row["blob_sha"], r"[0-9a-f]{40}")):
            fail(code)
        if row["status"] in ("renamed", "copied"):
            if not filename(row["previous_filename"]):
                fail(code)
        elif row["previous_filename"] is not None:
            fail(code)
        return ("file", row["filename"])
    fail(code)


def scope_key(value, code):
    fields(value, "op number state per_page", code)
    op, number = value["op"], value["number"]
    if type(op) is not str or op not in ROOT_OPS + NODE_OPS:
        fail(code)
    if (number is not None if op in ROOT_OPS else not positive(number)):
        fail(code)
    if value["state"] != ("all" if op in ("E02", "E03") else None):
        fail(code)
    if op in LIST_OPS:
        if type(value["per_page"]) is not int or value["per_page"] != PER_PAGE:
            fail(code)
    elif value["per_page"] is not None:
        fail(code)
    return op, number


def scope_value(key):
    op, number = key
    return {"op":op, "number":number, "state":"all" if op in ("E02","E03") else None,
            "per_page":PER_PAGE if op in LIST_OPS else None}


def order_scope(key):
    return key[0], key[1] or 0


def applicable(op, kind):
    if op in ("E05", "E13"):
        return kind == "PR"
    if op in ("E10","E11","E12","E14"):
        return kind == "ISSUE"
    return True


def plan_for(roots):
    return {**{(op,None):True for op in ROOT_OPS},
            **{(op,n):applicable(op,k) for n,k in roots.items() for op in NODE_OPS}}


def check_global(document, schema, code):
    if (document["schema"] != schema or document["mode"] != MODE or document["plan"] != PLAN
            or document["profile"] != PROFILE or not token(document["run_id"], r"[A-Za-z0-9._-]{1,64}")):
        fail(code)
    repo(document["repo"], code)


def page_numbers(op, page, nxt, last, code):
    if op in LIST_OPS:
        if not positive(page) or page > MAX_PAGES:
            fail(code)
        if any(v is not None and not positive(v) for v in (nxt,last)):
            fail(code)
    elif any(v is not None for v in (page,nxt,last)):
        fail(code)


def expected_key(op, key):
    """Validate manifest key shape without synthesizing a record."""
    if type(key) is not list:
        fail("INVALID_MANIFEST")
    prefix = {"E01":"repo","E02":"issue_view","E04":"issue_view","E03":"pull_view",
              "E05":"pull_view","E06":"comment","E07":"timeline","E08":"label","E09":"label",
              "E10":"ref","E11":"ref","E12":"ref","E14":"ref","E13":"file"}[op]
    if not key or key[0] != prefix:
        fail("INVALID_MANIFEST")
    if prefix == "ref":
        valid = len(key)==3 and positive(key[1]) and positive(key[2])
    elif prefix == "file":
        valid = len(key)==2 and filename(key[1])
    else:
        valid = len(key)==2 and positive(key[1])
    if not valid:
        fail("INVALID_MANIFEST")
    return tuple(key)


@dataclass
class Collection:
    key: tuple
    expected: list
    applicable: bool
    coverage: str = "UNKNOWN"
    reasons: set = field(default_factory=set)
    pages: list = field(default_factory=list)
    page_evidence: list = field(default_factory=list)
    rows: dict = field(default_factory=dict)
    conflicts: dict = field(default_factory=dict)
    raw: int = 0
    known_last: int | None = None
    absence: str = "NONE"
    stopped: bool = False

    def reject(self, code):
        self.coverage = "PARTIAL"
        self.reasons.add(code)
        self.stopped = True

    def evidence(self):
        return {key:digest for key,(digest,_) in self.rows.items()}


def load_manifest(raw, deadline):
    m = parse(raw, MAX_MANIFEST, "INVALID_MANIFEST")
    fields(m, "schema mode plan profile repo run_id observations", "INVALID_MANIFEST")
    check_global(m, "AG02-MANIFEST-V1", "INVALID_MANIFEST")
    if type(m["observations"]) is not list or len(m["observations"]) != 2:
        fail("INVALID_MANIFEST")
    plans, roots_by_obs, count = {}, {}, 0
    for obs, oid in zip(m["observations"], ("A","B"), strict=True):
        fields(obs, "id roots scopes", "INVALID_MANIFEST")
        if obs["id"] != oid or type(obs["roots"]) is not list or type(obs["scopes"]) is not list:
            fail("INVALID_MANIFEST")
        if count + len(ROOT_OPS) + len(obs["roots"])*len(NODE_OPS) > MAX_SCOPES:
            fail("BUDGET_LIMIT")
        roots = {}
        for root in obs["roots"]:
            fields(root,"number kind","INVALID_MANIFEST")
            n,k = root["number"],root["kind"]
            if not positive(n) or k not in ("ISSUE","PR") or n in roots:
                fail("INVALID_MANIFEST")
            roots[n] = k
        if list(roots) != sorted(roots):
            fail("INVALID_MANIFEST")
        plan = plan_for(roots)
        count += len(plan)
        if len(obs["scopes"]) != sum(plan.values()):
            fail("INVALID_MANIFEST")
        collections = {k:Collection(k, [], v, "UNKNOWN" if v else "NOT_APPLICABLE",
                                    stopped=not v) for k,v in plan.items()}
        prior = None
        for spec in obs["scopes"]:
            if monotonic()>deadline:
                fail("BUDGET_LIMIT")
            fields(spec,"scope pages","INVALID_MANIFEST")
            key = scope_key(spec["scope"],"INVALID_MANIFEST")
            if not plan.get(key) or (prior is not None and order_scope(key)<=order_scope(prior)):
                fail("INVALID_MANIFEST")
            prior = key
            pages = spec["pages"]
            if type(pages) is not list or not 1<=len(pages)<=MAX_PAGES:
                fail("INVALID_MANIFEST")
            if key[0] not in LIST_OPS and len(pages)!=1:
                fail("INVALID_MANIFEST")
            seen = set()
            known = None
            expected = []
            for index, pg in enumerate(pages,1):
                fields(pg,"page next_page declared_last records absence","INVALID_MANIFEST")
                n,nxt,last = pg["page"],pg["next_page"],pg["declared_last"]
                page_numbers(key[0],n,nxt,last,"INVALID_MANIFEST")
                if key[0] in LIST_OPS and (n!=index or (nxt is not None and nxt!=n+1)):
                    fail("INVALID_MANIFEST")
                if last is not None:
                    if known is not None and known!=last:
                        fail("INVALID_MANIFEST")
                    known=last
                if known is not None and (known<n or (nxt is None and known!=n) or
                                          (nxt is not None and nxt>known)):
                    fail("INVALID_MANIFEST")
                if index<len(pages) and nxt is None:
                    fail("INVALID_MANIFEST")
                if index==len(pages) and nxt is not None and n!=MAX_PAGES:
                    fail("INVALID_MANIFEST")
                rows=pg["records"]
                if type(rows) is not list or len(rows)>(PER_PAGE if key[0] in LIST_OPS else 1):
                    fail("INVALID_MANIFEST")
                if pg["absence"]=="NO_PARENT_FIXTURE":
                    if key[0]!="E14" or rows:
                        fail("INVALID_MANIFEST")
                elif pg["absence"]!="NONE" or (key[0] not in LIST_OPS and len(rows)!=1):
                    fail("INVALID_MANIFEST")
                records={}
                for item in rows:
                    fields(item,"key sha256","INVALID_MANIFEST")
                    identity=expected_key(key[0],item["key"])
                    if identity in seen or not token(item["sha256"],r"[0-9a-f]{64}"):
                        fail("INVALID_MANIFEST")
                    seen.add(identity)
                    records[identity]=item["sha256"]
                if list(records)!=sorted(records,key=canonical):
                    fail("INVALID_MANIFEST")
                expected.append((n,nxt,last,records,pg["absence"]))
            collections[key].expected=expected
        plans[oid]=collections
        roots_by_obs[oid]=roots
    return m,plans,roots_by_obs,count


def validate_attempts(attempts, result):
    if type(attempts) is not list or not 1<=len(attempts)<=MAX_PAGE_ATTEMPTS:
        fail("INVALID_ENVELOPE")
    if type(result) is not str or result not in RESULT_CODES:
        fail("INVALID_ENVELOPE")
    for pos, entry in enumerate(attempts):
        fields(entry,"http_status outcome","INVALID_ENVELOPE")
        status,outcome=entry["http_status"],entry["outcome"]
        retryable=(type(status) is int and (status==429 or 500<=status<=599))
        if outcome=="HTTP":
            if status is None:
                if result!="STATUS_INVALID" or pos!=len(attempts)-1:
                    fail("INVALID_ENVELOPE")
            elif type(status) is not int or not 100<=status<=599:
                fail("INVALID_ENVELOPE")
        elif outcome not in ("TIMEOUT","FIXTURE_MISSING") or status is not None:
            fail("INVALID_ENVELOPE")
        if pos<len(attempts)-1 and not (outcome=="HTTP" and retryable):
            fail("INVALID_ENVELOPE")
    if result in PROJECTION_ERRORS or result=="OK":
        valid=outcome=="HTTP" and status==200
    elif result=="RETRY_LIMIT":
        valid=outcome=="HTTP" and retryable and len(attempts)==MAX_PAGE_ATTEMPTS
    elif result=="REDIRECT_DENIED":
        valid=outcome=="HTTP" and type(status) is int and 300<=status<400
    elif result=="HTTP_DENIED":
        valid=outcome=="HTTP" and type(status) is int and status!=200 and not retryable and not 300<=status<400
    elif result=="STATUS_INVALID":
        valid=outcome=="HTTP" and status is None
    else:
        valid=outcome==result and status is None
    if not valid:
        fail("INVALID_ENVELOPE")


def retain_page_evidence(collection, envelope, verified):
    """Only typed, validated page metadata and validated record identities/digests."""
    collection.page_evidence.append({
        "page":envelope["page"],"next_page":envelope["next_page"],
        "declared_last":envelope["declared_last"],"known_last":collection.known_last,
        "tick_ms":envelope["tick_ms"],"result":envelope["result"],
        "attempts":[{"http_status":a["http_status"],"outcome":a["outcome"]}
                    for a in envelope["attempts"]],
        "absence":envelope["absence"],"raw":len(envelope["records"]),
        "unique":len({k for k,_ in verified}),
        "records":[{"key":list(k),"sha256":d}
                   for k,d in sorted(verified,key=lambda item:(canonical(item[0]),item[1]))]})


def ingest(collection, envelope, repository):
    op=collection.key[0]
    page,nxt,last=(envelope[k] for k in ("page","next_page","declared_last"))
    page_numbers(op,page,nxt,last,"INVALID_ENVELOPE")
    rows=envelope["records"]
    if type(rows) is not list or len(rows)>(PER_PAGE if op in LIST_OPS else 1):
        fail("INVALID_ENVELOPE")
    validate_attempts(envelope["attempts"],envelope["result"])
    if envelope["result"]!="OK":
        if rows or nxt is not None or last is not None or envelope["absence"]!="NONE":
            fail("INVALID_ENVELOPE")
        expected_page = len(collection.pages)+1 if op in LIST_OPS else None
        if page!=expected_page:
            fail("PAGE_SEQUENCE")
        retain_page_evidence(collection,envelope,[])
        collection.reject(envelope["result"])
        return
    index=len(collection.pages)
    if index>=len(collection.expected) or page!=collection.expected[index][0]:
        fail("PAGE_SEQUENCE")
    if op in LIST_OPS and nxt is not None and nxt!=page+1:
        fail("PAGE_SEQUENCE")
    if last is not None:
        if collection.known_last is not None and last!=collection.known_last:
            fail("LAST_CONFLICT")
        collection.known_last=last
    known=collection.known_last
    if known is not None and (known<page or (nxt is None and known!=page)
                              or (nxt is not None and nxt>known)):
        fail("LAST_CONFLICT")
    absence=envelope["absence"]
    if absence=="NO_PARENT_FIXTURE":
        if op!="E14" or rows:
            fail("INVALID_ENVELOPE")
    elif absence!="NONE" or (op not in LIST_OPS and len(rows)!=1):
        fail("INVALID_ENVELOPE")
    if op in LIST_OPS and not rows and nxt is not None:
        fail("EMPTY_PAGE_WITH_NEXT")
    collection.pages.append(page)
    collection.absence=absence
    collection.raw+=len(rows)
    if op=="E13" and collection.raw>FILES_LIMIT:
        fail("FILES_LIMIT")
    observed={}
    verified=[]
    bad=set()
    for row in rows:
        try:
            key=record_key(op,row,collection.key,repository)
        except Denied:
            bad.add("INVALID_RECORD")
            continue
        digest=fingerprint(row)
        if key in collection.rows:
            bad.add("DUPLICATE_RECORD")
            collection.conflicts.setdefault(key,{collection.rows[key][0]}).add(digest)
        else:
            collection.rows[key]=(digest,row)
        observed[key]=digest
        verified.append((key,digest))
    retain_page_evidence(collection,envelope,verified)
    _,enxt,elast,erecords,eabsence=collection.expected[index]
    if (nxt,last)!=(enxt,elast):
        bad.add("LAST_CONFLICT" if last!=elast else "PAGE_SEQUENCE")
    if observed!=erecords or absence!=eabsence:
        bad.add("RECORD_MISMATCH")
    if bad:
        collection.reasons.update(bad)
        collection.reject(sorted(bad)[0])
    elif op=="E13" and collection.raw>=FILES_LIMIT:
        collection.reject("FILES_LIMIT")
    elif page==MAX_PAGES and nxt is not None:
        collection.reject("PAGE_LIMIT")
    elif nxt is None:
        if index+1!=len(collection.expected):
            collection.reject("MISSING_PAGE")
        else:
            collection.coverage="COMPLETE"
            collection.stopped=True
    else:
        collection.coverage="PARTIAL"


def reconcile(collections, roots, repository, deadline):
    """Compare only projected facts; no mutation or synthesized graph edges."""
    flags=set()
    def mark(code,*cols):
        flags.add(code)
        for col in cols:
            if col is not None and col.applicable:
                col.reject(code)
    # Reverse identity within this observation and view; issue and pull IDs
    # are independent namespaces, but one source ID cannot name two numbers.
    for root_op,detail_op in (("E02","E04"),("E03","E05")):
        owners={}
        for key,col in collections.items():
            if key[0] not in (root_op,detail_op):
                continue
            if monotonic()>deadline:
                flags.add("BUDGET_LIMIT")
                return flags
            for _,row in col.rows.values():
                owners.setdefault(row["id"],{}).setdefault(row["number"],set()).add(key)
        for numbers in owners.values():
            if len(numbers)>1:
                mark("IDENTITY_CONFLICT",*(collections[k] for keys in numbers.values() for k in keys))
    issues,pulls=collections[("E02",None)],collections[("E03",None)]
    e02={k[1]:row for k,(_,row) in issues.rows.items()}
    e03={k[1]:row for k,(_,row) in pulls.rows.items()}
    observed={n:("PR" if v["is_pr"] else "ISSUE") for n,v in e02.items()}
    for n in e03:
        if n in observed and observed[n]!="PR":
            mark("IDENTITY_CONFLICT",issues,pulls)
        observed.setdefault(n,"PR")
    if observed!=roots or {n for n,v in e02.items() if v["is_pr"]}!=set(e03):
        mark("ROOT_MISMATCH",issues,pulls)
    for n in set(e02)&set(e03):
        if not e02[n]["is_pr"] or e02[n]["state"]!=e03[n]["state"]:
            mark("IDENTITY_CONFLICT",issues,pulls)
    labels=collections[("E08",None)]
    repo_labels_complete=labels.coverage=="COMPLETE"
    for n,kind in roots.items():
        if monotonic()>deadline:
            flags.add("BUDGET_LIMIT")
            return flags
        view=collections[("E04",n)]
        pv=collections[("E05",n)]
        label_view=collections[("E09",n)]
        arow=view.rows.get(("issue_view",n))
        brow=pv.rows.get(("pull_view",n))
        if arow:
            x=arow[1]
            y=e02.get(n)
            if x["is_pr"]!=(kind=="PR") or (y and (x["id"],x["state"],x["is_pr"])!=(y["id"],y["state"],y["is_pr"])):
                mark("IDENTITY_CONFLICT",view,issues)
        if brow:
            x=brow[1]
            y=e03.get(n)
            if kind!="PR" or (y and (x["id"],x["state"],x["draft"])!=(y["id"],y["state"],y["draft"])):
                mark("IDENTITY_CONFLICT",pv,pulls)
            if arow and arow[1]["state"]!=x["state"]:
                mark("IDENTITY_CONFLICT",view,pv)
        if repo_labels_complete and label_view.coverage=="COMPLETE":
            for k,(digest,_) in label_view.rows.items():
                if k not in labels.rows or labels.rows[k][0]!=digest:
                    mark("LABEL_CONFLICT",labels,label_view)
                    break
    # Snapshot completeness before marking new conflicts, so traversal order cannot suppress comparison.
    full={key for key,col in collections.items() if col.coverage=="COMPLETE"}
    root_complete=("E02",None) in full and ("E03",None) in full
    inverse={"E10":"E14","E14":"E10","E11":"E12","E12":"E11"}
    for key in sorted(collections,key=order_scope):
        if monotonic()>deadline:
            flags.add("BUDGET_LIMIT")
            return flags
        op,n=key
        if op not in inverse:
            continue
        col=collections[key]
        for ref in col.rows:
            _,rid,target=ref
            if rid!=repository["id"]:
                continue
            if target not in roots:
                mark("REFERENCE_CONFLICT" if root_complete else "MISSING_SCOPE",col)
                continue
            other=collections[(inverse[op],target)]
            if key in full and (inverse[op],target) in full:
                if ("ref",rid,n) not in other.rows:
                    mark("REFERENCE_CONFLICT",col,other)
            elif col.applicable:
                mark("REFERENCE_CONFLICT" if not other.applicable else "MISSING_SCOPE",col)
    return flags


def reduce_fixture(manifest, envelopes):
    """Pure reduction of pre-supplied fixture bytes, never invokes a source."""
    deadline=monotonic()+DEADLINE_SECONDS
    meta,plans,roots,count=load_manifest(manifest,deadline)
    if type(envelopes) is not tuple:
        fail("INVALID_ENVELOPE")
    diagnostics=set()
    budget={"scopes":count,"pages":0,"attempts":0,"raw_records":0,"bytes":len(manifest),"tick_ms":0}
    first_tick=None
    seen_b=False
    limit=False
    if len(envelopes)>MAX_ENVELOPES:
        diagnostics.add("BUDGET_LIMIT")
        limit=True
    for raw in (() if limit else envelopes):
        if monotonic()>deadline or type(raw) is not bytes or len(raw)>MAX_ENVELOPE or (
            budget["bytes"]+len(raw)>MAX_BYTES
        ):
            diagnostics.add("INVALID_ENVELOPE" if type(raw) is not bytes else "BUDGET_LIMIT")
            limit=True
            break
        budget["pages"]+=1
        budget["bytes"]+=len(raw)
        col=None
        try:
            e=parse(raw,MAX_ENVELOPE,"INVALID_ENVELOPE")
            fields(e,"schema mode plan profile repo run_id observation scope page tick_ms attempts result next_page declared_last records absence","INVALID_ENVELOPE")
            # Charge measurable declarations before binding, observation, tick
            # or scope checks. Reject overflow before ingesting this or later pages.
            attempts_valid=type(e["attempts"]) is list
            records_valid=type(e["records"]) is list
            attempts=len(e["attempts"]) if attempts_valid else 0
            records=len(e["records"]) if records_valid else 0
            if budget["attempts"]+attempts>MAX_ATTEMPTS or budget["raw_records"]+records>MAX_RECORDS:
                fail("BUDGET_LIMIT")
            budget["attempts"]+=attempts
            budget["raw_records"]+=records
            if not attempts_valid or not records_valid:
                fail("INVALID_ENVELOPE")
            check_global(e,"AG02-PAGE-V1","INVALID_ENVELOPE")
            if e["repo"]!=meta["repo"] or e["run_id"]!=meta["run_id"]:
                fail("SCOPE_MISMATCH")
            obs=e["observation"]
            if obs not in ("A","B") or (obs=="A" and seen_b):
                fail("INVALID_ENVELOPE")
            seen_b=seen_b or obs=="B"
            tick=e["tick_ms"]
            if type(tick) is not int or tick<budget["tick_ms"]:
                fail("INVALID_ENVELOPE")
            if tick>MAX_TICK_MS:
                fail("BUDGET_LIMIT")
            if first_tick is None:
                first_tick=tick
            budget["tick_ms"]=tick
            key=scope_key(e["scope"],"SCOPE_MISMATCH")
            col=plans[obs].get(key)
            if col is None or not col.applicable:
                col=None
                fail("UNEXPECTED_SCOPE")
            if col.stopped:
                # The supplied excess envelope is not consumed as a page of this collection.
                fail("PAGE_SEQUENCE")
            ingest(col,e,meta["repo"])
            if monotonic()>deadline:
                fail("BUDGET_LIMIT")
        except Denied as exc:
            code=str(exc)
            diagnostics.add(code)
            if col is not None:
                col.reject(code)
            if code=="BUDGET_LIMIT":
                limit=True
                break
    for obs,collections in plans.items():
        for col in collections.values():
            if col.applicable and not col.stopped:
                if col.pages:
                    col.reject("MISSING_PAGE")
                else:
                    col.reasons.add("MISSING_SCOPE")
                if limit:
                    col.reasons.add("BUDGET_LIMIT")
        diagnostics.update(reconcile(collections,roots[obs],meta["repo"],deadline))
    if roots["A"]!=roots["B"]:
        diagnostics.add("OBSERVATION_CHANGED")
    scopes=[]
    nodes={}
    complete=not diagnostics
    for key in sorted(set(plans["A"])|set(plans["B"]),key=order_scope):
        a,b=(plans[o].get(key) for o in ("A","B"))
        timed_out=monotonic()>deadline
        if timed_out:
            diagnostics.add("BUDGET_LIMIT")
            complete=False
        cover_a,cover_b=(c.coverage if c else "UNKNOWN" for c in (a,b))
        if timed_out:
            consistency="UNKNOWN"
        elif cover_a==cover_b=="NOT_APPLICABLE":
            consistency="UNKNOWN"
        elif cover_a==cover_b=="COMPLETE":
            consistency=("OBSERVED_STABLE" if a.evidence()==b.evidence() and a.absence==b.absence
                         else "CHANGED")
            if consistency=="CHANGED":
                diagnostics.add("OBSERVATION_CHANGED")
                complete=False
        else:
            consistency="UNKNOWN"
            diagnostics.add("OBSERVATION_MISSING")
            complete=False
        def project(c,oid):
            if c is None:
                return {"coverage":"UNKNOWN","raw":0,"unique":0,"expected_pages":[],
                        "observed_pages":[],"page_evidence":[],"records":[],"conflicts":[],"reasons":["MISSING_SCOPE"]}
            if timed_out:
                coverage=("NOT_APPLICABLE" if not c.applicable else
                          "PARTIAL" if c.pages else "UNKNOWN")
                return {"coverage":coverage,"raw":c.raw,"unique":len(c.rows),
                        "expected_pages":[],"observed_pages":c.pages[:],"page_evidence":[],"records":[],
                        "conflicts":[],"reasons":sorted(c.reasons|{"BUDGET_LIMIT"}),
                        "absence":c.absence}
            items=[]
            for identity,(digest,row) in sorted(c.rows.items(),key=lambda kv:canonical(kv[0])):
                items.append({"key":list(identity),"sha256":digest,"record":row})
                if key[0] in ("E02","E03","E04","E05"):
                    node=(meta["repo"]["id"],row["number"])
                    nodes.setdefault(node,[]).append({"observation":oid,"op":key[0],"key":list(identity),
                                                      "sha256":digest,"record":row})
            return {"coverage":c.coverage,"raw":c.raw,"unique":len(c.rows),
                    "expected_pages":[e[0] for e in c.expected],"observed_pages":c.pages[:],
                    "page_evidence":c.page_evidence[:],"records":items,"conflicts":[{"key":list(k),"sha256":sorted(v)}
                                                for k,v in sorted(c.conflicts.items(),key=lambda kv:canonical(kv[0]))],
                    "reasons":sorted(c.reasons),"absence":c.absence}
        scopes.append({"scope":scope_value(key),"A":project(a,"A"),"B":project(b,"B"),
                       "consistency":consistency})
    node_output=[]
    for key,evidence in sorted(nodes.items()):
        kinds={("PR" if e["op"] in ("E03","E05") or e["record"].get("is_pr") else "ISSUE")
               for e in evidence}
        kind=next(iter(kinds)) if len(kinds)==1 else "UNKNOWN"
        if kind=="UNKNOWN":
            diagnostics.add("IDENTITY_CONFLICT")
            complete=False
        node_output.append({"key":["node",*key],"kind":kind,"evidence":evidence})
    if monotonic()>deadline:
        diagnostics.add("BUDGET_LIMIT")
        complete=False
    return {"schema":"AG02-RESULT-V1","mode":MODE,"plan":PLAN,"profile":PROFILE,
            "repo":meta["repo"],"run_id":meta["run_id"],"manifest_sha256":hashlib.sha256(manifest).hexdigest(),
            "window":[first_tick,budget["tick_ms"]],
            "inventory_status":"COMPLETE" if complete and not diagnostics else "PARTIAL",
            "graph_coverage":"PARTIAL","closing_refs":"UNKNOWN","closing_refs_coverage":"PARTIAL",
            "scopes":scopes,"nodes":node_output,
            "diagnostics":sorted(diagnostics),"budget_counters":budget}


class InventoryStore:
    """Immutable serialized fixture snapshots; no file or external authority."""
    def __init__(self):
        self._complete={}
        self._partial={}

    @staticmethod
    def _key(repo_id):
        if not positive(repo_id):
            fail("INVALID_MANIFEST")
        return MODE,repo_id,REPO_NAME,PLAN,PROFILE,"all",PER_PAGE

    def collect(self, manifest, envelopes):
        result=reduce_fixture(manifest,envelopes)
        key=self._key(result["repo"]["id"])
        target=self._complete if result["inventory_status"]=="COMPLETE" else self._partial
        target[key]=canonical(result)
        return result

    def complete(self, repo_id):
        return self._complete.get(self._key(repo_id))

    def partial(self, repo_id):
        return self._partial.get(self._key(repo_id))
