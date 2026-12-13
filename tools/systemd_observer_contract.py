"""#584 3A: bounded offline observer facts, not an observer or stop executor.

No kernel reads, signal, unit call, lock acquisition, signing or CAS here.
Inputs are independently collected protected facts; results do not grant
authority or establish real consumer completeness.
"""
from __future__ import annotations

from dataclasses import dataclass
import re

from tools import release_retention as r
from tools import release_slots as s

MAX_RECORD = 4096
MAX_MEMBERS = 32  # light profile only, not a global API process limit
MAX_PID = 2**31 - 1
NS = 1_000_000_000
POLL_NS = 5 * NS
EXEC_NS = 270 * NS
TOTAL_NS = 300 * NS
STOP_NS = 30 * NS


def _positive(x):
    return s.uint(x, 1)


def _pid(x):
    return type(x) is int and 1 < x <= MAX_PID


def _digest(x):
    return type(x) is str and bool(r.HASH.fullmatch(x)) and x != "0"*64


def _raw(raw, limit=MAX_RECORD):
    s.require(type(raw) is bytes and 0 < len(raw) <= limit
              and raw.endswith(b"\n") and b"\x00" not in raw,
              "invalid kernel record")
    return raw


def _decimal(raw, *, minimum=0, maximum=2**63-1):
    s.require(bool(re.fullmatch(rb"0|[1-9][0-9]{0,19}", raw)),
              "invalid kernel integer")
    n=int(raw)
    s.require(minimum<=n<=maximum,"kernel integer range")
    return n


def process_stat(raw):
    """Parse host PID/starttime (field 22); comm may include ')', spaces.

    Other stat fields are not evidence of process ownership. The caller
    must use a pinned proc descriptor and compare before/after pidfd capture.
    """
    raw=_raw(raw)
    first,sep,rest=raw[:-1].partition(b" (")
    close=rest.rfind(b") ")
    s.require(bool(sep) and close>=0,"invalid proc stat")
    fields=rest[close+2:].split(b" ")
    s.require(len(fields)>=20 and len(fields[0])==1
              and fields[0] in tuple(bytes([x]) for x in b"RSDZTtXxKWPI"),
              "invalid proc stat fields")
    pid=_decimal(first,minimum=2,maximum=MAX_PID)
    ticks=_decimal(fields[19],minimum=1)
    return pid,ticks


def pidfd_target(raw):
    """Parse Pid from retained pidfd fdinfo; -1 is not STOP evidence.

    Descriptor ownership, capture ordering and poll readability must be
    established by the protected collector, not inferred from this value.
    """
    raw=_raw(raw)
    rows=[line[4:].strip() for line in raw.splitlines() if line.startswith(b"Pid:")]
    s.require(len(rows)==1,"unknown pidfd target")
    if rows[0]==b"-1":
        return None
    return _decimal(rows[0],minimum=2,maximum=MAX_PID)


def pid_list(raw):
    """Bounded complete light-cgroup member list, no silent deduplication."""
    if raw==b"" and type(raw) is bytes:
        return ()
    raw=_raw(raw)
    lines=raw[:-1].split(b"\n")
    s.require(len(lines)<=MAX_MEMBERS,"light member limit")
    ids=tuple(_decimal(x,minimum=2,maximum=MAX_PID) for x in lines)
    s.require(len(set(ids))==len(ids),"duplicate member")
    return tuple(sorted(ids))


def cgroup_events(raw):
    raw=_raw(raw)
    rows={}
    for line in raw[:-1].split(b"\n"):
        fields=line.split(b" ")
        s.require(len(fields)==2 and fields[0] in (b"populated",b"frozen")
                  and fields[0] not in rows and fields[1] in (b"0",b"1"),
                  "unknown cgroup event")
        rows[fields[0]]=fields[1]==b"1"
    s.require(b"populated" in rows,"missing populated")
    return rows[b"populated"],rows.get(b"frozen")


@dataclass(frozen=True)
class Boundary:
    # Matches #600 semantics: namespace inode identities, host cgroup path.
    pid_ns: int
    mount_ns: int
    network_ns: int
    user_ns: int
    cgroup_ns: int
    cgroup_path: str
    cgroup_device: tuple[int,int]
    cgroup_mount_id: int
    cgroup_inode: int
    fs_type: str


@dataclass(frozen=True)
class Process:
    pid: int
    start_ticks: int
    pidfd_token_sha256: str
    boundary: Boundary
    executable_sha256: str  # supplemental pin, not #600 PathIdentity
    uid: int
    gid: int


@dataclass(frozen=True)
class Member:
    tid: int
    tgid: int
    start_ticks: int
    boundary: Boundary
    uid: int
    gid: int


def _boundary(b):
    return (type(b) is Boundary
            and all(_positive(x) for x in (b.pid_ns,b.mount_ns,b.network_ns,
                                           b.user_ns,b.cgroup_ns,b.cgroup_mount_id,b.cgroup_inode))
            and type(b.cgroup_path) is str and 1<len(b.cgroup_path)<=512
            and b.cgroup_path.startswith("/")
            and all(re.fullmatch(r"[A-Za-z0-9_.@:-]+",x) and x not in (".","..")
                    for x in b.cgroup_path.split("/")[1:])
            and type(b.cgroup_device) is tuple and len(b.cgroup_device)==2
            and all(s.uint(x) for x in b.cgroup_device)
            and b.fs_type=="cgroup2")


def _process(p):
    return (type(p) is Process and _pid(p.pid) and _positive(p.start_ticks)
            and _digest(p.pidfd_token_sha256) and _boundary(p.boundary)
            and _digest(p.executable_sha256) and s.uint(p.uid,1) and s.uint(p.gid,1))


def light_members(expected, observed, members, *, populated, visibility_complete):
    """Check exact independently pinned identity and single-TGID membership.

    This is stricter light-profile checking, not an API-wide census.
    A successful result is only consistency of supplied facts.
    """
    s.require(_process(expected) and _process(observed) and observed==expected
              and populated is True and visibility_complete is True
              and type(members) is tuple and 1<=len(members)<=MAX_MEMBERS,
              "unknown process boundary")
    seen=set()
    leader=False
    for m in members:
        s.require(type(m) is Member and _pid(m.tid) and m.tid not in seen
                  and _pid(m.tgid) and m.tgid==expected.pid and _positive(m.start_ticks)
                  and m.boundary==expected.boundary and _boundary(m.boundary)
                  and s.uint(m.uid,1) and s.uint(m.gid,1)
                  and (m.uid,m.gid)==(expected.uid,expected.gid),
                  "foreign or ambiguous member")
        if m.tid==expected.pid:
            s.require(m.start_ticks==expected.start_ticks,"leader reused")
            leader=True
        seen.add(m.tid)
    s.require(leader,"missing leader")
    return tuple(sorted(seen))


def light_cgroup_records(expected, observed, members, *, procs, threads,
                         events, descendants_empty, visibility_complete,
                         no_escaped_tasks):
    """Cross-check the exact bounded direct membership records.

    Protected collector must independently prove recursive visibility
    and no escapes; direct files are not a recursive census.
    """
    populated,_=cgroup_events(events)
    ids=light_members(expected,observed,members,populated=populated,
                      visibility_complete=visibility_complete)
    s.require(pid_list(procs)==(expected.pid,) and pid_list(threads)==ids
              and descendants_empty is True and no_escaped_tasks is True,
              "incomplete cgroup membership")
    return ids


def stopped_facts(expected, original, boundary, *, pidfd_exited, populated,
                  members, no_writers, visibility_complete):
    """Positive evidence only; vanished path/PID, new handle or timeout fail.

    No exit signal is sent; no release or cleanup is authorized.
    """
    s.require(_process(expected) and _process(original) and original==expected
              and _boundary(boundary) and boundary==expected.boundary
              and pidfd_exited is True and populated is False
              and type(members) is tuple and not members
              and no_writers is True and visibility_complete is True,
              "STOP not positively established")
    return True


@dataclass(frozen=True)
class LocalWindow:
    boot_id: str
    reserved_ns: int
    last_checkpoint_ns: int
    pin_valid_until_ns: int
    execution_deadline_ns: int
    total_deadline_ns: int
    stop_started_ns: int | None = None


@dataclass(frozen=True)
class Decision:
    stop_required: bool
    freeze_required: bool
    reason: str
    execution_authorized: bool = False
    release_authorized: bool = False
    hold_authorized: bool = False


def local_decision(w, *, boot_id, now_ns, observation_ok, transport_ok,
                   pending_uncertain, previously_stopped_or_required):
    """Local watchdog obligation only; never wait for remote HOLD or CAS.

    Caller must retain STOP obligation across retries/restarts; this pure
    function cannot enforce a timer, persistence or delivery. Unknown facts
    require STOP and freeze. Even a healthy decision is not start permission.
    """
    def stop(reason):
        return Decision(True,True,reason)
    if previously_stopped_or_required is not False:
        return stop("latched-stop")
    if (type(w) is not LocalWindow or type(w.boot_id) is not str
            or not s.UUID.fullmatch(w.boot_id) or type(boot_id) is not str or boot_id!=w.boot_id
            or not all(s.uint(x) for x in (now_ns,w.reserved_ns,w.last_checkpoint_ns,
                                          w.pin_valid_until_ns,w.execution_deadline_ns,w.total_deadline_ns))
            or not w.reserved_ns<=w.last_checkpoint_ns<=now_ns
            or not w.reserved_ns<w.execution_deadline_ns<=w.reserved_ns+EXEC_NS
            or not w.execution_deadline_ns<w.total_deadline_ns<=w.reserved_ns+TOTAL_NS
            or not w.reserved_ns<w.pin_valid_until_ns):
        return stop("clock-or-policy")
    if pending_uncertain is not False:
        return stop("pending-uncertain")
    if transport_ok is not True:
        return stop("transport")
    if observation_ok is not True:
        return stop("observation")
    # Conservative local boundary at equality; reference HOLD predicates
    # are checked separately in #600 (strict > for reference deadlines).
    if now_ns>=w.pin_valid_until_ns or now_ns>=w.total_deadline_ns:
        return stop("absolute-deadline")
    if now_ns-w.last_checkpoint_ns>=POLL_NS:
        return stop("checkpoint")
    if w.stop_started_ns is not None:
        if not s.uint(w.stop_started_ns) or not w.reserved_ns<=w.stop_started_ns<=now_ns:
            return stop("clock-or-policy")
        if now_ns-w.stop_started_ns>=STOP_NS:
            return stop("stop-deadline")
        return stop("stopping")
    if now_ns>=w.execution_deadline_ns:
        return stop("execution-deadline")
    return Decision(False,False,"observe-only")


def protect_release_consumers(release_shas, consumer_shas):
    """Conservative active set from already qualified complete mapping.

    Not a census or Review provider: no completeness/exclusion flags
    are produced. Caller must hold #583 common lock while collecting.
    An unmapped consumer must be represented by an unknown entry and refuse,
    never omitted. Multiple API processes may refer to one release.
    """
    s.require(type(release_shas) is tuple and len(release_shas)<=r.HARD_LIMIT
              and all(type(x) is str and r.SHA.fullmatch(x) and x!="0"*40 for x in release_shas)
              and len(set(release_shas))==len(release_shas)
              and type(consumer_shas) is tuple and len(consumer_shas)<=256
              and all(type(x) is str and x in release_shas for x in consumer_shas),
              "unknown release consumer")
    return tuple(sorted(set(consumer_shas)))
