"""#583 stage 3: qualified retention and durable lifecycle, no materializer.

Only an independently provisioned v2 ledger can be used. Trusted latest
digest and protected qualification must be supplied by the controller;
no implicit enrollment, deletion, publication or recovery write.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
import hashlib
import json
import os
import stat

from tools import release_retention as r
from tools import release_slots as s

MAX_FILES = 16384
MAX_DEPTH = 24
MAX_HASH_BYTES = 512 * 1024**2
MAX_EVENTS = 128
ZERO = "0"*64


@dataclass(frozen=True)
class ReleasePin:
    sha: str
    manifest_sha256: str
    tree_sha: str
    runtime_sha256: str
    config_sha256: str
    db_compat_sha256: str
    origin_sha256: str


@dataclass(frozen=True)
class Review:
    inventory_sha256: str
    # Pins and ordering from independent source/origin and backup verifier.
    pins: tuple[ReleasePin, ...]
    newest_first: tuple[str, ...]
    active: tuple[str, ...]
    rollback: tuple[str, ...]
    pinned: tuple[str, ...]
    # External #584/#585 facts, not a process scan by this library.
    consumers_complete: bool
    writers_excluded: bool
    provenance_verified: bool
    rollback_verified: bool
    # Explicit independently approved cancellation, bound to token and
    # the exact current ledger digest; no cancellation on timeout.
    cancellation: tuple[str, str] | None = None
    # Prepare: event, token, exact head, independently approved dry-run hash.
    # Observe: event, token, exact head; separate absence approval.
    retirement: tuple[str, str, str, str] | tuple[str, str, str] | None = None


@dataclass(frozen=True)
class Slot:
    request: s.Request
    phase: str
    stage_identity: tuple | None = None
    manifest_sha256: str | None = None


def _stage(q):
    return ".staging-"+q.sha+"-"+q.token


def _hash(x):
    return type(x) is str and bool(r.HASH.fullmatch(x)) and x!=ZERO


def header(p):
    # v1 decoder refuses this header before any append.
    doc=json.loads(s.header(p))
    doc["schema"]=2
    return s.canonical(doc)+b"\n"


def _safe_attrs(fd):
    # No ACL/capability or other uncommitted extended attributes.
    info=os.fstat(fd)
    s.require(not info.st_mode & 0o7000 and not os.listxattr(fd),
              "unsupported special mode or xattrs")


def _file(fd,name,initial,mount,uid,counter):
    s.require(stat.S_ISREG(initial.st_mode) and initial.st_nlink==1
              and r._protected(initial,uid),"unsafe tree file")
    pin=os.open(name,os.O_PATH|os.O_NOFOLLOW|os.O_CLOEXEC,dir_fd=fd)
    f=None
    try:
        s.require(r._identity(os.fstat(pin))==r._identity(initial)
                  and r._mount_id(pin)==mount,"tree file substitution")
        f=os.open(f"/proc/self/fd/{pin}",os.O_RDONLY|os.O_NONBLOCK|os.O_CLOEXEC)
        s.require(r._identity(os.fstat(f))==r._identity(initial)
                  and r._mount_id(f)==mount,"tree file changed")
        _safe_attrs(f)
        counter[2]+=max(initial.st_size,initial.st_blocks*512)
        counter[1]+=initial.st_size
        s.require(counter[1]<=MAX_HASH_BYTES,"tree hash budget")
        h=hashlib.sha256()
        total=0
        while total<initial.st_size:
            chunk=os.read(f,min(65536,initial.st_size-total))
            s.require(bool(chunk),"short tree read")
            total+=len(chunk)
            h.update(chunk)
        s.require(os.read(f,1)==b"" and r._identity(os.fstat(f))==r._identity(initial)
                  and r._identity(r._stat(fd,name))==r._identity(initial),"tree file changed")
        return h.hexdigest()
    finally:
        if f is not None:
            os.close(f)
        os.close(pin)


def tree_inventory(fd,mount,uid):
    """Hash bounded regular-file/directory tree; reject links/special files.

    Manifest itself excluded to avoid circular commitment. All other
    paths, mode, owner/group, length and file bytes are committed.
    """
    rows=[]
    counter=[0,0,0]
    def walk(d,prefix,depth):
        s.require(depth<=MAX_DEPTH,"tree depth limit")
        before=os.fstat(d)
        s.require(r._mount_id(d)==mount and r._protected(before,uid),
                  "unsafe tree directory")
        _safe_attrs(d)
        if not prefix:
            rows.append({"path":"","kind":"dir","mode":stat.S_IMODE(before.st_mode),
                         "uid":before.st_uid,"gid":before.st_gid})
        counter[2]+=max(before.st_size,before.st_blocks*512)
        names=[]
        with os.scandir(d) as it:
            for entry in it:
                counter[0]+=1
                s.require(counter[0]<=MAX_FILES,"tree entry budget")
                names.append(entry.name)
        for name in sorted(names):
            if not prefix and name==r.MANIFEST:
                info=r._stat(d,name)
                counter[2]+=max(info.st_size,info.st_blocks*512)
                continue
            # Deliberately conservative portable manifest path profile.
            s.require(name not in (".","..") and all(32<=ord(c)<127 for c in name),
                      "unsupported tree path")
            path=prefix+name
            info=r._stat(d,name)
            row={"path":path,"mode":stat.S_IMODE(info.st_mode),"uid":info.st_uid,"gid":info.st_gid}
            if stat.S_ISDIR(info.st_mode):
                child=r._dir(d,name)
                try:
                    s.require(r._identity(os.fstat(child))==r._identity(info),"directory changed")
                    rows.append(dict(row,kind="dir"))
                    walk(child,path+"/",depth+1)
                    s.require(r._identity(r._stat(d,name))==r._identity(info),"directory changed")
                finally:
                    os.close(child)
            else:
                h=_file(d,name,info,mount,uid,counter)
                rows.append(dict(row,kind="file",bytes=info.st_size,sha256=h))
        s.require(r._identity(os.fstat(d))==r._identity(before),"tree changed")
    walk(fd,"",0)
    return s.digest(s.canonical(rows)),counter[2],counter[0]+1


def tree_digest(fd,mount,uid):
    return tree_inventory(fd,mount,uid)[0]


def _verified(releases,name,pin,p,request=None):
    s.require(type(pin) is ReleasePin and type(pin.sha) is str and r.SHA.fullmatch(pin.sha)
              and type(pin.tree_sha) is str and r.SHA.fullmatch(pin.tree_sha)
              and all(_hash(x) for k,x in asdict(pin).items() if k.endswith("_sha256")),
              "invalid release pin")
    fd=r._dir(releases,name)
    try:
        before=os.fstat(fd)
        h,mid=r._manifest(fd,pin.sha,p.release_mount.mount_id,p.uid)
        s.require(h==pin.manifest_sha256,"manifest not independently pinned")
        # Reopen the already validated manifest through pinned descriptor.
        m=os.open(r.MANIFEST,os.O_PATH|os.O_NOFOLLOW,dir_fd=fd)
        try:
            s.require(r._identity(os.fstat(m))==mid,"manifest changed")
            rd=os.open(f"/proc/self/fd/{m}",os.O_RDONLY|os.O_NONBLOCK)
            try:
                _safe_attrs(rd)
                raw=os.read(rd,r.MAX_MANIFEST+1)
                s.require(s.digest(raw)==h and r._identity(os.fstat(rd))==mid,
                          "manifest changed")
            finally:
                os.close(rd)
        finally:
            os.close(m)
        doc=json.loads(raw)
        s.require(all(doc[k]==value for k,value in asdict(pin).items()
                      if k not in ("sha","manifest_sha256")),"manifest commitment mismatch")
        digest,allocated,inodes=tree_inventory(fd,p.release_mount.mount_id,p.uid)
        s.require(digest==doc["inventory_sha256"],"materialized tree digest mismatch")
        if request is not None:
            s.require(allocated<=request.bytes and inodes<=request.inodes,
                      "materialized staging exceeds reservation budget")
        s.require(r._manifest(fd,pin.sha,p.release_mount.mount_id,p.uid)==(h,mid)
                  and r._identity(os.fstat(fd))==r._identity(before)
                  and r._identity(r._stat(releases,name))==r._identity(before),
                  "release changed during verification")
        return (before.st_dev,before.st_ino),h
    finally:
        os.close(fd)


def _decode(raw,p):
    prefix=header(p)
    s.require(raw.startswith(prefix) and raw.endswith(b"\n"),"wrong epoch or torn ledger")
    slots={}
    prior=s.digest(prefix)
    events=0
    for line in raw[len(prefix):].split(b"\n")[:-1]:
        events+=1
        s.require(events<=MAX_EVENTS,"event limit")
        row=json.loads(line,object_pairs_hook=r._no_duplicates)
        s.require(type(row) is dict and set(row)=={"previous","event","request","identity","manifest","inventory","qualification"}
                  and row["previous"]==prior and s.canonical(row)==line
                  and _hash(row["inventory"]) and _hash(row["qualification"])
                  and type(row["request"]) is dict and set(row["request"])=={"token","sha","bytes","inodes"},
                  "invalid event")
        q=s.Request(**row["request"])
        s.require(s._request_ok(q),"invalid request")
        event=row["event"]
        old=slots.get(q.token)
        identity=row["identity"]
        manifest=row["manifest"]
        if event=="reserve":
            s.require(old is None and all(x.request.sha!=q.sha or x.phase in ("cancelled","retired") for x in slots.values())
                      and identity is None and manifest is None,"duplicate reservation")
            new=Slot(q,"reserved")
        else:
            s.require(old is not None and old.request==q,"unknown reservation")
            if event=="stage":
                s.require(old.phase=="reserved" and type(identity) is list and len(identity)==2
                          and all(s.uint(x,1) for x in identity) and _hash(manifest),"invalid staging event")
                new=Slot(q,"staged",tuple(identity),manifest)
            elif event=="publish":
                s.require(old.phase=="staged" and identity==list(old.stage_identity)
                          and manifest==old.manifest_sha256,"invalid publication event")
                new=Slot(q,"published",old.stage_identity,manifest)
            elif event=="retire_prepare":
                s.require(old.phase=="published" and not any(x.phase=="retiring" for x in slots.values())
                          and identity==list(old.stage_identity)
                          and manifest==old.manifest_sha256,"invalid retirement intent")
                new=Slot(q,"retiring",old.stage_identity,manifest)
            elif event=="retire_observed":
                s.require(old.phase=="retiring" and identity==list(old.stage_identity)
                          and manifest==old.manifest_sha256,"invalid retirement observation")
                new=Slot(q,"retired",old.stage_identity,manifest)
            elif event=="cancel":
                s.require(old.phase=="reserved" and identity is None and manifest is None,"invalid cancellation")
                new=Slot(q,"cancelled")
            else:
                raise s.Refused("unknown lifecycle event")
        slots[q.token]=new
        s.require(sum(x.phase in ("reserved","staged","published","retiring") for x in slots.values())<=r.HARD_LIMIT,
                  "reservation history exceeds hard limit")
        prior=s.digest(line+b"\n")
    return slots,prior,events


def _qualified(inv,review,releases,p):
    s.require(type(review) is Review and review.inventory_sha256==inv.digest
              and all(x is True for x in (review.consumers_complete,review.writers_excluded,
                                         review.provenance_verified,review.rollback_verified))
              and all(type(x) is tuple for x in (review.pins,review.newest_first,review.active,review.rollback,review.pinned)),
              "missing independent qualification")
    s.require(all(type(x) is ReleasePin for x in review.pins),"invalid pin set")
    pins={x.sha:x for x in review.pins}
    names={e.name for e in inv.entries if e.kind=="release"}
    s.require(len(pins)==len(review.pins) and names<=set(pins),"missing release pin")
    for name in names:
        _verified(releases,name,pins[name],p)
    protected=tuple(sorted(set(review.active+review.rollback+review.pinned)))
    q=r.Qualification(inv.digest,review.newest_first,protected,True,True,True,True)
    result=r.plan(inv,q)
    s.require(result["planning_ready"],"unsafe inventory or consumers")
    return pins,q


def _state(inv,slots,pins,releases,p):
    physical={e.name:e for e in inv.entries}
    stages={_stage(x.request):x for x in slots.values() if x.phase in ("reserved","staged")}
    allowed_pins={e.name for e in inv.entries if e.kind=="release"} | {
        x.request.sha for x in slots.values() if x.phase in ("reserved","staged")}
    s.require(set(pins)<=allowed_pins,"unexpected release pin")
    s.require(all(e.kind!="staging" or e.name in stages for e in inv.entries),"unknown staging")
    pending=[]
    transitions=[]
    absent_retiring=0
    for x in slots.values():
        q=x.request
        staged=physical.get(_stage(q))
        final=physical.get(q.sha)
        if x.phase in ("cancelled","retired"):
            s.require(staged is None,"terminal stage reappeared")
            if x.phase=="retired" and final is not None:
                # A retired tree cannot silently reappear as an unmanaged
                # release. A new token and new identity need their own lifecycle.
                new_owner=any(y.request.sha==q.sha and y.request.token!=q.token
                              and y.phase in ("staged","published","retiring")
                              and y.stage_identity==(final.identity[0],final.identity[1])
                              for y in slots.values())
                s.require(new_owner and (final.identity[0],final.identity[1])!=x.stage_identity,
                          "retired release reappeared")
            continue
        if x.phase=="retiring":
            s.require(staged is None,"retiring stage reappeared")
            if final is None:
                # The physical tree is absent, but the slot remains charged
                # until an independently approved observation is recorded.
                absent_retiring+=1
                transitions.append(("retire_observed",q,x.stage_identity,x.manifest_sha256))
            else:
                s.require((final.identity[0],final.identity[1])==x.stage_identity
                          and final.manifest_sha256==x.manifest_sha256,"retiring identity changed")
            continue
        if x.phase=="published":
            s.require(final is not None and staged is None
                      and (final.identity[0],final.identity[1])==x.stage_identity
                      and final.manifest_sha256==x.manifest_sha256,"published identity missing or changed")
            continue
        pending.append(q)
        if x.phase=="reserved":
            s.require(final is None,"unrecorded publication")
            if staged is not None:
                s.require(q.sha in pins,"staging pin missing")
                ident,h=_verified(releases,_stage(q),pins[q.sha],p,q)
                transitions.append(("stage",q,ident,h))
        else:
            s.require((staged is None)!=(final is None),"ambiguous staged release")
            name=_stage(q) if staged is not None else q.sha
            s.require(q.sha in pins,"staging pin missing")
            ident,h=_verified(releases,name,pins[q.sha],p,q)
            s.require(ident==x.stage_identity and h==x.manifest_sha256,"stage identity changed")
            if final is not None:
                transitions.append(("publish",q,ident,h))
    occupied=len(physical)+absent_retiring+sum(_stage(q) not in physical and q.sha not in physical for q in pending)
    s.require(occupied<=r.HARD_LIMIT,"slot overflow")
    return occupied,pending,transitions


def transact(p,expected_digest,review_provider,*,event=None,request=None,retain=r.DEFAULT_RETAIN,
             expected_plan_sha256=None):
    """Inspect or append exactly one lifecycle event under the common lock.

    review_provider is a TRUSTED controller callback (not user input).
    On mismatch with independently retained head, report freeze via Refused.
    No automatic adoption of a complete unacknowledged event.
    """
    try:
        s.require(_hash(expected_digest) and callable(review_provider),"missing trusted ledger head")
        s.require(expected_plan_sha256 is None or
                  (event is None and _hash(expected_plan_sha256)),"invalid revalidation request")
        with s._locked(p) as fds:
            root,base,releases,state,lock,log=fds
            raw=s._read(log)
            s.require(s.digest(raw)==expected_digest,"ledger head mismatch; manual reconciliation")
            slots,prior,n=_decode(raw,p)
            inv=r.scan(p.base)
            s.require(inv.base_identity[1]==p.base_inode and inv.releases_identity[1]==p.releases_inode
                      and inv.mount_id==p.release_mount.mount_id,"inventory identity mismatch")
            review=review_provider(inv)
            pins,q=_qualified(inv,review,releases,p)
            occupied,pending,transitions=_state(inv,slots,pins,releases,p)
            retiring={x.request.sha for x in slots.values() if x.phase=="retiring"}
            s.require(not retiring.intersection(q.protected_releases),
                      "retiring release now protected")
            s.require(not retiring.intersection(s.target for s in inv.selectors),
                      "retiring release selected")
            report=r.plan(inv,q,retain=retain)
            # Never offer pending publication or staged content as candidates.
            held={x.request.sha for x in slots.values() if x.phase in ("reserved","staged","retiring")}
            candidates=[x for x in report["candidates"] if x not in held]
            result={"state":"RECONCILE" if transitions or retiring else "STABLE",
                    "occupied_slots":occupied,"pending_tokens":[x.token for x in pending],
                    "observed_transitions":[x[0]+":"+x[1].token for x in transitions],
                    "candidates":[] if transitions or retiring else candidates,"ledger_sha256":expected_digest,
                    "persisted":False,"materialization_authorized":False,
                    "deletion_authorized":False,"execution_authorized":False}
            # Exclude only the retirement approval itself from the plan
            # commitment, so approval can bind a prior dry-run without a
            # circular hash. Full event review digest still includes approval.
            plan_sha256=s.digest(s.canonical({"ledger":expected_digest,"inventory":inv.digest,
                "qualification":s.digest(s.canonical(asdict(replace(review,retirement=None)))),"retain":retain,
                "state":result["state"],"candidates":result["candidates"]}))
            result["plan_sha256"]=plan_sha256
            s.require(expected_plan_sha256 is None or expected_plan_sha256==plan_sha256,
                      "retention plan changed")
            record=None
            if event is not None:
                s.require(s._request_ok(request) and n<MAX_EVENTS,"invalid request or event budget")
                old=slots.get(request.token)
                ident=h=None
                if event=="reserve":
                    s.require(not transitions and not retiring and occupied<r.HARD_LIMIT and old is None
                              and all(x.request.sha!=request.sha or x.phase in ("cancelled","retired") for x in slots.values())
                              and all(x.name!=request.sha for x in inv.entries),"reservation refused")
                    s._budget(p,s._capacity(root,releases),pending+[request])
                elif event=="cancel":
                    s.require(review.cancellation==(request.token,expected_digest) and not transitions and old==Slot(request,"reserved")
                              and all(x.name not in (_stage(request),request.sha) for x in inv.entries),
                              "cancellation not qualified")
                elif event=="retire_prepare":
                    s.require(review.retirement==(event,request.token,expected_digest,plan_sha256)
                              and not retiring and not transitions
                              and old is not None and old.request==request
                              and old.phase=="published" and request.sha in result["candidates"],
                              "retirement preparation not qualified")
                    ident,h=old.stage_identity,old.manifest_sha256
                else:
                    if event=="retire_observed":
                        s.require(review.retirement==(event,request.token,expected_digest),
                                  "retirement observation not approved")
                    matches=[x for x in transitions if x[:2]==(event,request)]
                    s.require(len(matches)==1,"transition not uniquely observed")
                    _,_,ident,h=matches[0]
                record=s.canonical({"previous":prior,"event":event,"request":asdict(request),
                                    "identity":ident,"manifest":h,"inventory":inv.digest,
                                    "qualification":s.digest(s.canonical(asdict(review)))})+b"\n"
                s.require(len(raw)+len(record)<=s.MAX_LEDGER,"ledger capacity")
                _decode(raw+record,p)
                # Retain aggregate growth budget through publication observation.
                s._budget(p,s._capacity(root,releases),pending+([request] if event=="reserve" else []))
            s._recheck(p,*fds)
            s.require(r.scan(p.base)==inv and s._read(log)==raw
                      and review_provider(inv)==review,"state or qualification changed")
            _qualified(inv,review,releases,p)
            _state(inv,slots,pins,releases,p)
            if record is None:
                s._budget(p,s._capacity(root,releases),pending)
                s.require(r.scan(p.base)==inv and s._read(log)==raw,
                          "state changed during retention validation")
                s._recheck(p,*fds)
                s.require(review_provider(inv)==review and r.scan(p.base)==inv
                          and s._read(log)==raw,"final retention qualification changed")
                return result
            s._budget(p,s._capacity(root,releases),pending+([request] if event=="reserve" else []))
            s.require(os.write(log,record)==len(record),"partial event")
            os.fsync(log)
            os.fsync(state)
            s._recheck(p,*fds)
            s.require(s._read(log)==raw+record and r.scan(p.base)==inv
                      and review_provider(inv)==review,"uncertain event acknowledgement")
            _qualified(inv,review,releases,p)
            _state(inv,slots,pins,releases,p)
            s._budget(p,s._capacity(root,releases),pending+([request] if event=="reserve" else []))
            # New state must independently be inspected on next call.
            after,_,_=_decode(raw+record,p)
            final_occupied,final_pending,final_transitions=_state(inv,after,pins,releases,p)
            s._recheck(p,*fds)
            s.require(review_provider(inv)==review and r.scan(p.base)==inv
                      and s._read(log)==raw+record,"final event readback changed")
            return dict(result,state="EVENT_RECORDED",persisted=True,candidates=[],plan_sha256=None,
                        occupied_slots=final_occupied,
                        pending_tokens=[x.token for x in final_pending],
                        observed_transitions=[x[0]+":"+x[1].token for x in final_transitions],
                        ledger_sha256=s.digest(raw+record))
    except (OSError,ValueError,TypeError,AttributeError,RecursionError,OverflowError,KeyError) as exc:
        if isinstance(exc,s.Refused):
            raise
        raise s.Refused("unqualified or uncertain lifecycle; no automatic recovery") from exc

def inspect_recovery(p,expected_digest):
    """Read-only classification under the same lock, no adoption or reset.

    A complete single append after the independently known prefix may be
    an unacknowledged event; its validity does not prove its authority.
    Never use a returned digest as trusted head without external review.
    """
    result={"state":"FREEZE","observed_sha256":None,"persisted":False,
            "materialization_authorized":False,"deletion_authorized":False,
            "execution_authorized":False,"head_adopted":False}
    try:
        s.require(_hash(expected_digest),"missing expected head")
        with s._locked(p) as fds:
            raw=s._read(fds[-1])
            _decode(raw,p)
            s._recheck(p,*fds)
            s.require(s._read(fds[-1])==raw,"ledger changed")
            current=s.digest(raw)
            result["observed_sha256"]=current
            if current==expected_digest:
                result["state"]="HEAD_MATCH_REQUIRES_INVENTORY"
            else:
                prefix=raw[:raw.rfind(b"\n",0,-1)+1]
                if prefix and s.digest(prefix)==expected_digest:
                    result["state"]="UNACKNOWLEDGED_EVENT"
    except (OSError,ValueError,TypeError,AttributeError,RecursionError,OverflowError,KeyError):
        pass
    return result
