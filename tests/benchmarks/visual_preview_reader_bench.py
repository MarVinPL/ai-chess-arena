"""Opt-in synthetic benchmark, never a production store/reader initializer.

Use the documented empty scratch on /data and bounded transient test units.
No real captures, production data, socket activation, or cache-dropping.
Cold refers to a new Reader instance, not host page cache.
"""
import argparse
import hashlib
import json
import os
import random
import resource
import signal
import socket
import struct
import sys
import threading
import time
import zlib
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from tools import visual_preview as vp, visual_preview_gallery as gallery, visual_preview_local as local
from tools import www_visual_preview as www
from tools.visual_preview_local_store import Store, LocalSeries, encode, utcnow
from tools.visual_preview_access import Access
from tools.visual_preview_access_migration import transition
from tools.visual_preview_reader import Reader, serve_connection, alarm, REQUEST_SECONDS, HOST


def chunk(kind,payload):
    return struct.pack(">I",len(payload))+kind+payload+struct.pack(">I",zlib.crc32(kind+payload)&0xffffffff)


def make_png(w,h,target,rng):
    stride=4*w+1
    size=stride*h
    assert size<=vp.MAX_DECODED
    raw=bytearray(size)
    n=min(size,max(0,target-32768))
    raw[:n]=rng.randbytes(n)
    raw[::stride]=bytes(h)
    while True:
        compressed=zlib.compress(raw,1)
        data=(bytes.fromhex("89504e470d0a1a0a")
              +chunk(b"IHDR",struct.pack(">IIBBBBB",w,h,8,6,0,0,0))
              +chunk(b"IDAT",compressed)+chunk(b"IEND",b""))
        if len(data)<=target:break
        end=max(0,n-max(65536,len(data)-target+32768))
        assert end<n
        raw[end:n]=bytes(n-end)
        n=end
    assert vp.png_dimensions(data)==(w,h)
    return data,size


def build(root,sha,access=None):
    assert not list(root.iterdir()),"fixture root must be empty"
    assert vp.valid_hex(sha,vp.SHA)
    os.umask(0o077)
    store=Store(root/"store")
    store.root.mkdir(mode=0o700)
    store.initialize_synthetic()
    now=utcnow()
    rng=random.Random(591)
    series=[]; metrics={}; unique=set()
    largest=(0,None,None)
    for platform in ("www","android"):
        cases=www.expected_images() if platform=="www" else [
            (f"fixture{i}",4096,2047,vp.png_name(f"fixture{i}","dark",4096,2047)) for i in range(12)]
        targets=[min(vp.MAX_PNG,(w*4+1)*h+4096) for _,w,h,_ in cases]
        if platform=="www":
            excess=max(0,sum(targets)-vp.MAX_TOTAL)
            for i,(_,w,h,_) in enumerate(cases):
                if w==1348:targets[i]-=(excess+5)//6
        else:targets=[vp.MAX_PNG]+[(vp.MAX_TOTAL-vp.MAX_PNG)//11]*11
        totals=[]; decoded_total=0
        for _ in range(5):
            cid=str(uuid4())
            path=store.root/"series"/platform/cid
            path.mkdir(mode=0o700)
            images=[]
            for (scenario,w,h,name),target in zip(cases,targets):
                data,decoded=make_png(w,h,target,rng)
                digest=gallery.digest(data)
                assert digest not in unique
                unique.add(digest)
                (path/name).write_bytes(data)
                images.append(dict(scenario=scenario,theme="dark",width=w,height=h,path=name,size=len(data),sha256=digest))
                decoded_total+=decoded
                if len(data)>largest[0]:largest=(len(data),f"/series/{platform}/{cid}/{name}",digest)
            total=sum(i["size"] for i in images)
            assert .98*vp.MAX_TOTAL<=total<=vp.MAX_TOTAL
            totals.append(total)
            c=dict(origin="vps",evidence_class="synthetic-test",repository=vp.REPOSITORY,platform=platform,
                   capture_id=cid,execution_id=str(uuid4()),source_sha=sha,build_sha=sha,input_sha256="b"*64,
                   version="benchmark-fixture",runtime="synthetic-fixture",runtime_version="fixture-1",
                   runtime_release_sha256="d"*64,data_profile="synthetic-offline",
                   created_at=gallery.iso(now),expires_at=gallery.iso(now+timedelta(days=7)))
            m=dict(schema=2,status="synthetic-test",capture=c,images=images)
            data=encode(m)
            (path/"manifest.json").write_bytes(data)
            pin=gallery.digest(data)
            sums={i["path"]:i["sha256"] for i in images}
            sums["manifest.json"]=pin
            (path/"SHA256SUMS").write_text("".join(f"{h}  {n}\n" for n,h in sorted(sums.items())))
            receipt=dict(schema=2,capture=c,manifest_sha256=pin,protected=False)
            (path/"receipt.json").write_bytes(encode(receipt))
            series.append(LocalSeries(receipt,m,local.validate_receipt(receipt,now)))
        metrics[platform]=dict(series=5,images=60,png_bytes=sum(totals),series_bytes=totals,decoded_bytes=decoded_total)
    # Trusted fixture construction only; validate the complete inventory below.
    with store._locked() as (fd,dev,state):
        ledger,html=store._publication(dict(schema=1,mode="synthetic-test",observed_at=gallery.iso(now),
                       receipts=[],index_sha256="0"*64),series,now)
        (store.root/".state/ledger.json").write_bytes(encode(ledger))
        (store.root/"index.html").write_bytes(html)
    plan=store.dry_run()
    assert plan["physical_counts"]=={"www":5,"android":5} and plan["inventory_complete"]
    metrics.update(inventory=plan,unique_png=len(unique),largest_path=largest[1],largest_bytes=largest[0],largest_sha256=largest[2])
    if access is not None:
        transition(store,access)
        assert Store(store.root,access=access).dry_run()['inventory_complete']
    (root/"metrics.json").write_text(json.dumps(metrics))
    print(json.dumps(metrics),flush=True)


def run(root,case,repeat,access=None):
    assert os.geteuid()!=0 and os.statvfs(root).f_flag&os.ST_RDONLY
    cg=Path("/sys/fs/cgroup")/Path(Path("/proc/self/cgroup").read_text().strip().split(":",2)[2]).relative_to("/")
    limits={k:(cg/k).read_text().strip() for k in ("memory.max","cpu.max","pids.max")}
    assert limits=={"memory.max":"268435456","cpu.max":"25000 100000","pids.max":"32"},limits
    meta=json.loads((root/"metrics.json").read_text())
    assert meta["unique_png"]==120
    path="/" if case=="html" else meta["largest_path"]
    r=Reader(Store(root/"store",access=access))
    signal.signal(signal.SIGALRM,alarm)
    ok=True
    for phase in ("cold","warm"):
        a,b=socket.socketpair()
        received=[];errors=[]
        def client():
            try:
                with a:
                    a.settimeout(35)
                    a.sendall(f"GET {path} HTTP/1.1\r\nHost: {HOST}\r\n\r\n".encode())
                    while True:
                        x=a.recv(65536)
                        if not x:break
                        received.append(x)
            except Exception as e:errors.append(type(e).__name__)
        thread=threading.Thread(target=client)
        start=time.monotonic(); cpu=time.process_time()
        before=len(r._structure_cache._proofs)
        thread.start()
        with b:
            signal.setitimer(signal.ITIMER_REAL,REQUEST_SECONDS)
            try:serve_connection(b,r,os.getuid())
            except Exception as e:errors.append(type(e).__name__)
            finally:signal.setitimer(signal.ITIMER_REAL,0)
        thread.join(6)
        elapsed=time.monotonic()-start
        raw=b"".join(received)
        header,sep,body=raw.partition(b"\r\n\r\n")
        code=header.split(b"\r\n")[0].decode("ascii",errors="replace") if header else "NO_RESPONSE"
        lengths=[int(x.split(b":",1)[1]) for x in header.split(b"\r\n") if x.lower().startswith(b"content-length:")]
        integrity=(hashlib.sha256(body).hexdigest()==meta["largest_sha256"] if case=="png"
                   else body.count(b"<section hidden data-series=")==10)
        complete=bool(sep and lengths==[len(body)])
        passed=code=="HTTP/1.1 200 OK" and complete and integrity and not errors and elapsed<=20
        out=dict(case=case,repeat=repeat,phase=phase,elapsed_s=round(elapsed,3),cpu_s=round(time.process_time()-cpu,3),
                 http=code,bytes=len(body),complete=complete,integrity=integrity,errors=errors,
                 proofs_before=before,proofs_after=len(r._structure_cache._proofs),limits=limits,
                 peak_bytes=int((cg/"memory.peak").read_text()),rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                 oom_events=(cg/"memory.events").read_text(),target_pass=passed)
        print(json.dumps(out),flush=True)
        ok &= passed
        if not complete or not integrity or len(r._structure_cache._proofs)!=120:break
    return 0 if ok else 1


def main():
    p=argparse.ArgumentParser()
    p.add_argument("mode",choices=("build","html","png"))
    p.add_argument("root",type=Path)
    p.add_argument("--sha")
    p.add_argument("--repeat",type=int,default=1)
    p.add_argument("--split",action="store_true",help="disposable numeric UID fixture only")
    args=p.parse_args()
    access=Access(2000594,2000595,2000592,2000593) if args.split else None
    base=Path("/data/development/arena-visual-preview-bench")
    root=args.root
    assert root.is_absolute() and root.resolve()==root and root.name=="fixture" and root.parent.parent==base
    assert root.parent.name.startswith("6p4d4." if args.split else "6p4d3.") and root.is_dir()
    assert os.stat(root).st_dev==os.stat("/data").st_dev
    assert os.geteuid()!=0
    if access is None:
        assert os.stat(root).st_uid==os.geteuid()
    else:
        access.actor(write=args.mode=="build")
        assert os.stat(root).st_uid==access.writer_uid
        assert os.geteuid()==(access.writer_uid if args.mode=="build" else access.reader_uid)
    if args.mode=="build":
        build(root,args.sha,access)
        return 0
    return run(root,args.mode,args.repeat,access)


if __name__=="__main__":
    raise SystemExit(main())
