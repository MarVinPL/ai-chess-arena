"""Independent synthetic oracle for the frozen AG-02 V1 contract."""
import ast
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from tools import arena_graph_inventory as inv

STAMP = "2026-01-01T00:00:00Z"
STAMP2 = "2026-01-02T00:00:00Z"
ROOT = ("E01","E02","E03","E08")
NODE = ("E04","E05","E06","E07","E09","E10","E11","E12","E13","E14")
LIST = {"E02","E03","E06","E07","E08","E09","E10","E11","E12","E13"}


def encode(x):
    return json.dumps(x,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False).encode()


def digest(x):
    return hashlib.sha256(encode(x)).hexdigest()


def key_for(op,r):
    if op=="E01":
        return ["repo",r["id"]]
    if op in ("E02","E04"):
        return ["issue_view",r["number"]]
    if op in ("E03","E05"):
        return ["pull_view",r["number"]]
    if op=="E06":
        return ["comment",r["id"]]
    if op=="E07":
        return ["timeline",r["id"]]
    if op in ("E08","E09"):
        return ["label",r["id"]]
    if op=="E13":
        return ["file",r["filename"]]
    return ["ref",r["target"]["repo_id"],r["target"]["number"]]


def scope(op,n=None):
    return {"op":op,"number":n,"state":"all" if op in ("E02","E03") else None,
            "per_page":100 if op in LIST else None}


def issue(n,pr=False,state="open"):
    return {"id":10000+n,"number":n,"is_pr":pr,"state":state,"updated_at":STAMP}


def pull(n,state="open",draft=False):
    return {"id":20000+n,"number":n,"state":state,"draft":draft,"updated_at":STAMP}


def ref(n,rid=101):
    return {"target":{"repo_id":rid,"number":n}}


def label(n):
    return {"id":n,"name":f"label-{n}","color":"aa00ff"}


def file(n):
    return {"filename":f"toy/{n}.txt","status":"modified","blob_sha":"a"*40,"previous_filename":None}


def make_source(roots, rid=101):
    by={}
    by["E01",None]=[{"id":rid,"full_name":"MarVinPL/ai-chess-arena"}]
    by["E02",None]=[issue(n,k=="PR","open" if n%2 else "closed") for n,k in roots.items()]
    by["E03",None]=[pull(n,"open" if n%2 else "closed",n%2==1) for n,k in roots.items() if k=="PR"]
    by["E08",None]=[]
    for n,k in roots.items():
        by["E04",n]=[deepcopy(next(r for r in by["E02",None] if r["number"]==n))]
        for op in ("E06","E07","E09"):
            by[op,n]=[]
        if k=="PR":
            by["E05",n]=[deepcopy(next(r for r in by["E03",None] if r["number"]==n))]
            by["E13",n]=[]
        else:
            for op in ("E10","E11","E12","E14"):
                by[op,n]=[]
    return by


def build(roots_a=None, source_a=None, roots_b=None, source_b=None, rid=101, splits=None):
    """The oracle is built from authored synthetic source records before candidate mutation."""
    roots_a={1:"ISSUE",2:"PR"} if roots_a is None else roots_a
    roots_b=roots_a if roots_b is None else roots_b
    source_a=make_source(roots_a,rid) if source_a is None else source_a
    source_b=deepcopy(source_a) if source_b is None else source_b
    common={"mode":"FIXTURE_ONLY","plan":"AG02-FIXTURE-V1","profile":"AG02-BOUNDED-V1",
            "repo":{"id":rid,"full_name":"MarVinPL/ai-chess-arena"},"run_id":"synthetic-run"}
    m={"schema":"AG02-MANIFEST-V1",**common,"observations":[]}
    envelopes=[]
    tick=0
    for oid,roots,source in (("A",roots_a,source_a),("B",roots_b,source_b)):
        obs={"id":oid,"roots":[{"number":n,"kind":k} for n,k in sorted(roots.items())],"scopes":[]}
        m["observations"].append(obs)
        for (op,n),records in sorted(source.items(),key=lambda kv:(kv[0][0],kv[0][1] or 0)):
            spec={"scope":scope(op,n),"pages":[]}
            obs["scopes"].append(spec)
            chunk=(splits or {}).get((oid,op,n),100)
            pages=([records[i:i+chunk] for i in range(0,len(records),chunk)] or [[]]) if op in LIST else [records]
            full_count=len(pages)
            for i,rs in enumerate(pages[:100],1):
                page=i if op in LIST else None
                nxt=i+1 if op in LIST and i<full_count else None
                last=full_count if op in LIST else None
                absence="NO_PARENT_FIXTURE" if op=="E14" and not rs else "NONE"
                oracle=[{"key":key_for(op,r),"sha256":digest(r)} for r in rs]
                oracle.sort(key=lambda x:encode(x["key"]))
                spec["pages"].append({"page":page,"next_page":nxt,"declared_last":last,
                                      "records":oracle,"absence":absence})
                tick+=1
                envelopes.append({"schema":"AG02-PAGE-V1",**deepcopy(common),"observation":oid,
                                  "scope":scope(op,n),"page":page,"tick_ms":tick,
                                  "attempts":[{"http_status":200,"outcome":"HTTP"}],"result":"OK",
                                  "next_page":nxt,"declared_last":last,"records":deepcopy(rs),
                                  "absence":absence})
    return m,envelopes


def deliver(m,env):
    return inv.reduce_fixture(encode(m),tuple(map(encode,env)))


def page_of(env,op,n=None,obs="A",page=None):
    return next(e for e in env if e["observation"]==obs and e["scope"]["op"]==op
                and e["scope"]["number"]==n and (page is None or e["page"]==page))


def collection(result,op,n=None):
    return next(s for s in result["scopes"] if s["scope"]["op"]==op and s["scope"]["number"]==n)


def error(e,status,result,outcome="HTTP",attempts=None):
    e.update(attempts=attempts or [{"http_status":status,"outcome":outcome}],result=result,
             records=[],next_page=None,declared_last=None,absence="NONE")


class FixtureV1(unittest.TestCase):
    def assert_partial(self,result,op=None,n=None,reason=None):
        self.assertEqual(result["inventory_status"],"PARTIAL")
        self.assertEqual(result["graph_coverage"],"PARTIAL")
        if op:
            s=collection(result,op,n)
            self.assertIn(s["A"]["coverage"],("PARTIAL","UNKNOWN"))
            if reason:
                self.assertIn(reason,s["A"]["reasons"])

    def test_T201_root_multiplage_overlap(self):
        roots={n:"ISSUE" for n in range(1,102)}
        roots.update({102:"PR",103:"PR"})
        m,env=build(roots)
        result=deliver(m,env)
        self.assertEqual(result["inventory_status"],"COMPLETE")
        self.assertEqual(len(result["nodes"]),103)
        self.assertEqual(sum(n["kind"]=="ISSUE" for n in result["nodes"]),101)
        self.assertEqual(sum(n["kind"]=="PR" for n in result["nodes"]),2)
        a=collection(result,"E02")["A"]
        self.assertEqual((a["observed_pages"],a["raw"],a["unique"]),([1,2],103,103))
        self.assertEqual(collection(result,"E03")["A"]["unique"],2)
        kinds=[n["key"][-1] for n in result["nodes"]]
        self.assertEqual(kinds,list(range(1,104)))
        self.assertEqual(result["graph_coverage"],"PARTIAL")

    def test_T202_root_identity(self):
        for mutation in ("missing","extra","is_pr","state","id","draft","field"):
            m,env=build()
            e=page_of(env,"E02",page=1)
            if mutation=="missing":
                e["records"].pop()
            elif mutation=="extra":
                e["records"].append(issue(99,True))
            elif mutation=="is_pr":
                e["records"][1]["is_pr"]=False
            elif mutation=="state":
                page_of(env,"E05",2)["records"][0]["state"]="open"
            elif mutation=="id":
                page_of(env,"E04",1)["records"][0]["id"]=99999
            elif mutation=="draft":
                page_of(env,"E05",2)["records"][0]["draft"]=True
            else:
                del e["records"][0]["number"]
            with self.subTest(mutation=mutation):
                self.assert_partial(deliver(m,env))
        # Issue-view and pull-view IDs intentionally distinct; no false conflict.
        self.assertEqual(deliver(*build())["inventory_status"],"COMPLETE")

    def test_T203_applicability_empty_parent(self):
        m,env=build()
        r=deliver(m,env)
        self.assertEqual(r["inventory_status"],"COMPLETE")
        self.assertEqual(collection(r,"E13",1)["A"]["coverage"],"NOT_APPLICABLE")
        self.assertEqual(collection(r,"E14",2)["A"]["coverage"],"NOT_APPLICABLE")
        self.assertEqual(collection(r,"E14",1)["A"]["absence"],"NO_PARENT_FIXTURE")
        self.assertEqual(collection(r,"E06",1)["A"]["unique"],0)
        error(page_of(env,"E14",1),404,"HTTP_DENIED")
        self.assert_partial(deliver(m,env),"E14",1,"HTTP_DENIED")
        m,env=build()
        env.remove(page_of(env,"E06",1))
        self.assert_partial(deliver(m,env),"E06",1,"MISSING_SCOPE")
        m,env=build()
        e=page_of(env,"E14",1)
        e["scope"]["number"]=2
        self.assert_partial(deliver(m,env))
        roots={1:"ISSUE",3:"ISSUE"}
        src=make_source(roots)
        src["E10",1]=[ref(3)]
        src["E14",3]=[ref(1)]
        self.assertEqual(deliver(*build(roots,src))["inventory_status"],"COMPLETE")

    def test_T204_collection_multiplage(self):
        roots={1:"ISSUE",2:"PR"}
        src=make_source(roots)
        src["E08",None]=[label(n) for n in range(1,102)]
        src["E09",1]=deepcopy(src["E08",None])
        src["E06",1]=[{"id":n,"updated_at":STAMP} for n in range(1,102)]
        src["E07",1]=[{"id":n,"event":"commented","created_at":STAMP,"target":None} for n in range(1,102)]
        for op in ("E10","E11","E12"):
            src[op,1]=[ref(n,999) for n in range(1,102)]
        src["E13",2]=[file(n) for n in range(1,102)]
        r=deliver(*build(roots,src))
        self.assertEqual(r["inventory_status"],"COMPLETE")
        for op,n in (("E06",1),("E07",1),("E08",None),("E09",1),("E10",1),("E11",1),("E12",1),("E13",2)):
            s=collection(r,op,n)["A"]
            self.assertEqual((s["observed_pages"],s["raw"],s["unique"]),([1,2],101,101))

    def test_T205_sequence_and_duplicate(self):
        roots={1:"ISSUE"}
        src=make_source(roots)
        src["E06",1]=[{"id":n,"updated_at":STAMP} for n in range(1,4)]
        for mutation in ("skip","last","duplicate","conflict","scope","malformed","extra"):
            m,env=build(roots,src,splits={("A","E06",1):1,("B","E06",1):1})
            e=page_of(env,"E06",1,page=2)
            if mutation=="skip":
                e["page"]=3
            elif mutation=="last":
                e["declared_last"]=4
            elif mutation in ("duplicate","conflict"):
                e["records"][0]["id"]=1
                if mutation=="conflict":
                    e["records"][0]["updated_at"]=STAMP2
            elif mutation=="scope":
                e["scope"]["number"]=99
            elif mutation=="malformed":
                e["records"][0]["id"]=True
            else:
                e["records"][0]["raw_secret"]="SYNTHETIC_SECRET_MARKER"
            with self.subTest(mutation=mutation):
                r=deliver(m,env)
                self.assert_partial(r,"E06",1)
                s=collection(r,"E06",1)["A"]
                self.assertNotIn(3,s["observed_pages"])
                self.assertNotIn("SYNTHETIC_SECRET_MARKER",repr(r))
                if mutation in ("duplicate","conflict"):
                    self.assertEqual((s["raw"],s["unique"]),(2,1))
                    self.assertIn("DUPLICATE_RECORD",s["reasons"])

    def test_T206_attempt_terminal_rules(self):
        for status,result,outcome in ((401,"HTTP_DENIED","HTTP"),(403,"HTTP_DENIED","HTTP"),
                (404,"HTTP_DENIED","HTTP"),(301,"REDIRECT_DENIED","HTTP"),
                (None,"TIMEOUT","TIMEOUT"),(200,"JSON_INVALID","HTTP"),(200,"LINK_DENIED","HTTP")):
            m,env=build()
            error(page_of(env,"E06",1),status,result,outcome)
            self.assert_partial(deliver(m,env),"E06",1,result)
        m,env=build()
        e=page_of(env,"E06",1)
        e["attempts"]=[{"outcome":"HTTP","http_status":x} for x in (429,503,200)]
        self.assertEqual(deliver(m,env)["inventory_status"],"COMPLETE")
        for statuses in ((429,503,500),(401,200),(429,500,500,200)):
            m,env=build()
            e=page_of(env,"E06",1)
            if len(statuses)==3:
                error(e,500,"RETRY_LIMIT",attempts=[{"outcome":"HTTP","http_status":x} for x in statuses])
                reason="RETRY_LIMIT"
            else:
                e["attempts"]=[{"outcome":"HTTP","http_status":x} for x in statuses]
                reason="INVALID_ENVELOPE"
            self.assert_partial(deliver(m,env),"E06",1,reason)

    def test_T207_caps_and_budgets(self):
        roots={2:"PR"}
        src=make_source(roots)
        for count,expected in ((2999,"COMPLETE"),(3000,"PARTIAL")):
            src["E13",2]=[file(n) for n in range(count)]
            r=deliver(*build(roots,src))
            self.assertEqual(r["inventory_status"],expected)
            if count==3000:
                self.assertIn("FILES_LIMIT",collection(r,"E13",2)["A"]["reasons"])
        roots={1:"ISSUE"}
        src=make_source(roots)
        src["E06",1]=[{"id":n,"updated_at":STAMP} for n in range(1,102)]
        m,env=build(roots,src,splits={("A","E06",1):1,("B","E06",1):1})
        r=deliver(m,env)
        self.assert_partial(r,"E06",1,"PAGE_LIMIT")
        self.assertEqual(len(collection(r,"E06",1)["A"]["observed_pages"]),100)
        m,env=build()
        raw=encode(m)
        es=tuple(map(encode,env))
        for name,value in (("MAX_ENVELOPES",1),("MAX_ATTEMPTS",1),("MAX_RECORDS",1),
                           ("MAX_BYTES",len(raw)),("MAX_ENVELOPE",1),("MAX_TICK_MS",1)):
            with self.subTest(budget=name),patch.object(inv,name,value):
                r=inv.reduce_fixture(raw,es)
                self.assert_partial(r)
                self.assertIn("BUDGET_LIMIT",r["diagnostics"])
        with patch.object(inv,"MAX_SCOPES",1):
            with self.assertRaisesRegex(inv.Denied,"BUDGET_LIMIT"):
                inv.reduce_fixture(raw,es)
        with patch.object(inv,"MAX_MANIFEST",1):
            with self.assertRaisesRegex(inv.Denied,"INVALID_MANIFEST"):
                inv.reduce_fixture(raw,es)
        with patch.object(inv,"DEADLINE_SECONDS",-1):
            with self.assertRaisesRegex(inv.Denied,"BUDGET_LIMIT"):
                inv.reduce_fixture(raw,es)
        with patch.object(inv,"MAX_BYTES",len(raw)+sum(map(len,es))),patch.object(inv,"MAX_ENVELOPES",len(es)):
            self.assertEqual(inv.reduce_fixture(raw,es)["inventory_status"],"COMPLETE")
        # Supplied but denied extra scope still counts declared attempts and rows.
        m,env=build()
        e=page_of(env,"E06",1)
        e["scope"]["number"]=99
        e["records"]=[{"id":44,"updated_at":STAMP}]
        r=deliver(m,env)
        self.assert_partial(r)
        self.assertEqual(r["budget_counters"]["attempts"],len(env))
        self.assertEqual(r["budget_counters"]["raw_records"],sum(len(x["records"]) for x in env))

    def test_T208_observation_drift(self):
        roots={1:"ISSUE",2:"PR"}
        a=make_source(roots)
        a["E06",1]=[{"id":n,"updated_at":STAMP} for n in range(1,4)]
        b=deepcopy(a)
        b["E06",1].reverse()
        m,env=build(roots,a,source_b=b,splits={("A","E06",1):1,("B","E06",1):2})
        r=deliver(m,env)
        self.assertEqual(r["inventory_status"],"COMPLETE")
        self.assertEqual(collection(r,"E06",1)["consistency"],"OBSERVED_STABLE")
        for mutation in ("add","remove","change","change_key","label","relation","draft"):
            b=deepcopy(a)
            if mutation=="add":
                b["E06",1].append({"id":4,"updated_at":STAMP})
            elif mutation=="remove":
                b["E06",1].pop()
            elif mutation=="change":
                b["E06",1][0]["updated_at"]=STAMP2
            elif mutation=="change_key":
                b["E06",1][0]["id"]=99
            elif mutation=="label":
                b["E08",None]=[label(7)]
            elif mutation=="relation":
                b["E11",1]=[ref(5,999)]
            else:
                b["E03",None][0]["draft"]=True
                b["E05",2][0]["draft"]=True
            with self.subTest(mutation=mutation):
                r=deliver(*build(roots,a,source_b=b))
                self.assert_partial(r)
                self.assertIn("OBSERVATION_CHANGED",r["diagnostics"])
        # A/B root-plan change is drift even with individually valid observations.
        roots_b={1:"ISSUE",3:"PR"}
        r=deliver(*build(roots,a,roots_b=roots_b,source_b=make_source(roots_b)))
        self.assert_partial(r)
        self.assertIn("OBSERVATION_CHANGED",r["diagnostics"])
        m,env=build()
        r=deliver(m,[e for e in env if e["observation"]=="A"])
        self.assert_partial(r)
        self.assertEqual(collection(r,"E01")["consistency"],"UNKNOWN")

    def test_T209_native_inverse_and_external(self):
        roots={1:"ISSUE",3:"ISSUE"}
        src=make_source(roots)
        src["E12",1]=[ref(3),ref(123,999)]
        src["E11",3]=[ref(1)]
        src["E10",1]=[ref(3)]
        src["E14",3]=[ref(1)]
        r=deliver(*build(roots,src))
        self.assertEqual(r["inventory_status"],"COMPLETE")
        self.assertFalse(any(s["scope"]["number"]==123 for s in r["scopes"]))
        bad=deepcopy(src); bad["E11",3]=[]
        self.assert_partial(deliver(*build(roots,bad)),"E12",1,"REFERENCE_CONFLICT")
        m,env=build(roots,src)
        env.remove(page_of(env,"E11",3))
        self.assert_partial(deliver(m,env),"E12",1,"MISSING_SCOPE")
        self.assertNotIn("QUEUE_NEXT",repr(r))
        self.assertNotIn("CLOSES",repr(r))
        mislabeled=make_source({1:"ISSUE"})
        mislabeled["E08",None]=[label(7)]
        mislabeled["E09",1]=[{"id":7,"name":"different","color":"aa00ff"}]
        self.assert_partial(deliver(*build({1:"ISSUE"},mislabeled)),"E09",1,"LABEL_CONFLICT")

    def test_T210_aggregate_not_full_graph(self):
        r=deliver(*build())
        self.assertEqual((r["inventory_status"],r["graph_coverage"],r["closing_refs"],r["closing_refs_coverage"]),
                         ("COMPLETE","PARTIAL","UNKNOWN","PARTIAL"))
        m,env=build()
        error(page_of(env,"E05",2),404,"HTTP_DENIED")
        self.assert_partial(deliver(m,env),"E05",2,"HTTP_DENIED")
        m,env=build()
        env.remove(page_of(env,"E06",1,obs="B"))
        self.assert_partial(deliver(m,env))

    def test_T211_snapshot_and_redaction(self):
        m,env=build()
        store=inv.InventoryStore()
        r=store.collect(encode(m),tuple(map(encode,env)))
        old=store.complete(101)
        self.assertIsNotNone(old)
        r["nodes"].clear()
        self.assertEqual(store.complete(101),old) # caller mutation cannot modify stored bytes.
        page_of(env,"E06",1)["records"]=[{"id":1,"updated_at":STAMP,"body":"SECRET_SENTINEL"}]
        r=store.collect(encode(m),tuple(map(encode,env)))
        self.assert_partial(r)
        self.assertEqual(store.complete(101),old)
        self.assertIsNotNone(store.partial(101))
        self.assertNotIn(b"SECRET_SENTINEL",store.partial(101))
        self.assertIsNone(store.complete(102))
        bad=deepcopy(m)
        bad["mode"]="LIVE"
        with self.assertRaisesRegex(inv.Denied,"INVALID_MANIFEST"):
            store.collect(encode(bad),tuple(map(encode,env)))
        self.assertEqual(store.complete(101),old)

    def test_AG24_R1_source_identity_and_snapshot(self):
        roots={1:"ISSUE",2:"ISSUE",3:"PR",4:"PR"}
        m,env=build(roots)
        store=inv.InventoryStore()
        store.collect(encode(m),tuple(map(encode,env)))
        old=store.complete(101)
        self.assertIsNotNone(old)
        for root,detail,a,b in (("E02","E04",1,2),("E03","E05",3,4)):
            with self.subTest(view=root):
                src=make_source(roots)
                source_id=src[detail,a][0]["id"]
                next(r for r in src[root,None] if r["number"]==b)["id"]=source_id
                src[detail,b][0]["id"]=source_id
                m,env=build(roots,src)
                r=store.collect(encode(m),tuple(map(encode,env)))
                self.assert_partial(r,root,reason="IDENTITY_CONFLICT")
                self.assertEqual(store.complete(101),old)

    def test_AG24_R2_page_provenance(self):
        roots={}
        src=make_source(roots)
        src["E08",None]=[label(1),label(2)]
        m,env=build(roots,src,splits={("A","E08",None):1,("B","E08",None):1})
        for field in ("last","retry"):
            outputs=[]
            for pos in (1,2):
                mm,ee=deepcopy(m),deepcopy(env)
                if field=="last":
                    spec=next(s for s in mm["observations"][0]["scopes"] if s["scope"]["op"]=="E08")
                    for i in (1,2):
                        last=2 if i==pos else None
                        spec["pages"][i-1]["declared_last"]=last
                        page_of(ee,"E08",page=i)["declared_last"]=last
                else:
                    page_of(ee,"E08",page=pos)["attempts"].insert(0,{"http_status":429,"outcome":"HTTP"})
                r=deliver(mm,ee)
                self.assertEqual(r["inventory_status"],"COMPLETE")
                self.assertEqual(r["manifest_sha256"],digest(mm))
                evidence=collection(r,"E08")["A"]["page_evidence"]
                self.assertEqual(evidence[pos-1]["records"],[{"key":["label",pos],"sha256":digest(label(pos))}])
                if field=="last":
                    self.assertEqual(evidence[pos-1]["declared_last"],2)
                else:
                    self.assertEqual(evidence[pos-1]["attempts"][0]["http_status"],429)
                outputs.append(evidence)
            self.assertNotEqual(*outputs)

    def test_AG24_R3_budget_before_binding(self):
        m,env=build()
        bad=deepcopy(env[0])
        bad["run_id"]="foreign"
        bad["attempts"]=[{"http_status":429,"outcome":"HTTP"}]*3
        bad["records"]=[label(i) for i in (1,2,3)]
        for limit in ("MAX_ATTEMPTS","MAX_RECORDS"):
            with self.subTest(limit=limit),patch.object(inv,limit,2):
                r=deliver(m,[bad]+env)
                self.assert_partial(r)
                self.assertIn("BUDGET_LIMIT",r["diagnostics"])
                self.assertTrue(all(not s[o]["observed_pages"] for s in r["scopes"] for o in ("A","B")))

    def test_T212_oracle_and_determinism(self):
        m,env=build()
        self.assertEqual(encode(deliver(m,env)),encode(deliver(m,env)))
        page_of(env,"E03")["records"][0]["draft"]=True
        self.assert_partial(deliver(m,env))
        raw=encode(m)
        duplicate=raw.replace(b'"mode":"FIXTURE_ONLY"',b'"mode":"FIXTURE_ONLY","mode":"FIXTURE_ONLY"',1)
        for invalid in (duplicate,raw+b" ",raw.replace(b'"schema":',b'"extra":1,"schema":',1)):
            with self.assertRaisesRegex(inv.Denied,"INVALID_MANIFEST"):
                inv.reduce_fixture(invalid,tuple(map(encode,env)))
        with self.assertRaisesRegex(inv.Denied,"INVALID_ENVELOPE"):
            inv.reduce_fixture(raw,iter(()))
        tree=ast.parse(Path(inv.__file__).read_text())
        imported={a.name for n in ast.walk(tree) if isinstance(n,ast.Import) for a in n.names}
        imported.update(n.module for n in ast.walk(tree) if isinstance(n,ast.ImportFrom))
        self.assertEqual(imported,{"dataclasses","datetime","hashlib","json","re","time"})
        self.assertFalse(any(isinstance(n,ast.Call) and isinstance(n.func,ast.Name)
                             and n.func.id in {"print","open","exec","eval","__import__"}
                             for n in ast.walk(tree)))


if __name__=="__main__":
    unittest.main()
