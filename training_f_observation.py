"""Non-authorizing, bounded schema-10 fixture observation.

This module never calls an admission, recovery, repair or execution path.
Each tournament is examined under its own existing ordered locks. The
result is a sequential observation, not an atomic global availability view.
"""
from contextlib import ExitStack
from dataclasses import asdict,dataclass,field
import sqlite3
import time

from training_backend import ContractError,_id,_int
import training_local_resources as lr
import training_tournament_chain as tc

MAX_RESPONSE=2048
_STATES=frozenset(("RESERVED","DISPATCH_PENDING","UNKNOWN","STOPPING"))
_BARRIERS=frozenset(("PENDING_RESULT","D_BARRIER","E_BARRIER"))
_HOLDS=frozenset(("GRAPH_HOLD","JOURNAL_HOLD","OBSERVATION_CHANGED"))
_ERRORS=(ContractError,OSError,sqlite3.Error,ValueError,TypeError,KeyError,IndexError,OverflowError,RecursionError)

@dataclass(frozen=True)
class FObservationV1:
    status:str
    scope:tuple|None=None
    resource:str|None=None
    kind:str|None=None
    state:str|None=None
    generation:int|None=None
    state_rev:int|None=None
    reasons:tuple=()
    schema:int=field(default=1,init=False)
    snapshot_only:bool=field(default=True,init=False)
    live_allowed:bool=field(default=False,init=False)
    qualification:str=field(default="SEQUENTIAL_RESOURCE",init=False)

    def __post_init__(self):
        if (type(self.reasons) is not tuple or any(type(v) is not str for v in self.reasons)
                or self.reasons!=tuple(sorted(set(self.reasons)))):
            raise ContractError("F_OBSERVATION")
        owner=(self.kind,self.state,self.generation,self.state_rev)
        if self.status=="HOLD":
            if self.scope is not None or self.resource is not None or any(v is not None for v in owner) or len(self.reasons)!=1 or self.reasons[0] not in _HOLDS:
                raise ContractError("F_OBSERVATION")
        elif self.status in ("OWNER_RETAINED","NO_OWNER_OBSERVED"):
            if (type(self.scope) is not tuple or len(self.scope)!=2 or not all(_id(v) for v in self.scope)
                    or not _id(self.resource) or not set(self.reasons)<=_BARRIERS):
                raise ContractError("F_OBSERVATION")
            if self.status=="OWNER_RETAINED":
                if (self.kind not in lr.KINDS or self.state not in _STATES
                        or not _int(self.generation,1,lr.MAX_GRANTS) or not _int(self.state_rev,0,4)):
                    raise ContractError("F_OBSERVATION")
            elif any(v is not None for v in owner) or self.reasons:
                raise ContractError("F_OBSERVATION")
        else:raise ContractError("F_OBSERVATION")
        if len(lr.raw(asdict(self)))>MAX_RESPONSE:raise ContractError("F_OBSERVATION")

    def canonical_bytes(self):
        return lr.raw(asdict(self))

def _hold(reason):
    return FObservationV1("HOLD",reasons=(reason,))

class FObservationFixture:
    """Trusted coordinator reader; no Worker-facing endpoint or token egress."""
    def __init__(self,control):
        from training_lifecycle import FixtureStopRecovery
        if type(control) is not FixtureStopRecovery or control._e_profile is None:
            raise ContractError("F_PROFILE_HOLD")
        self._control=control

    def _scope(self,scope,authority):
        c=self._control
        if (authority is not c._reader or type(scope) is not tuple or len(scope)!=2
                or not all(_id(v) for v in scope) or scope not in c._worker_identities):
            raise ContractError("UNAUTHORIZED")
        return "local-"+c._local_aliases[scope]

    def _graph(self,db,r):
        c=self._control
        c._check_integrity(db)
        # Bound local history before materializing the existing exact graph.
        if db.execute("SELECT count(*) FROM execution_local_history").fetchone()[0]>8*lr.MAX_GRANTS*5:
            raise ContractError("F_GRAPH_HOLD")
        history,active,last=lr.check_graph(db,c._store_uuid,c._local_aliases,c._local_producers,c)
        if any(t not in c._tournaments for t, in db.execute(
                "SELECT DISTINCT tournament_id FROM execution_inference_jobs WHERE resource_id=?",(r,))):
            raise ContractError("F_GRAPH_HOLD")
        return history,active

    @staticmethod
    def _view(db,scope,r,history,active):
        old=active.get(r)
        if old is None:return FObservationV1("NO_OWNER_OBSERVED",scope,r)
        ref,body,_=old
        marker=history[(r,ref.generation,0)][1]["details"]
        flags=[]
        if "d_request_sha256" in marker:flags.append("D_BARRIER")
        if any(k.startswith("e_") for k in marker):flags.append("E_BARRIER")
        if db.execute("""SELECT 1 FROM execution_inference_jobs WHERE resource_id=?
            AND generation=? AND result_json IS NOT NULL AND applied_checkpoint IS NULL""",
            (r,ref.generation)).fetchone():flags.append("PENDING_RESULT")
        return FObservationV1("OWNER_RETAINED",scope,r,ref.kind,body["state"],
                             ref.generation,body["revision"],tuple(sorted(flags)))

    def _snapshot(self,scope,r,j,anchor=None,journals=None):
        c=self._control
        # mode=ro only: no _prepare_control_db (which can recover a hot
        # SQLite journal), no auth clock savepoint, no generic ensure().
        try:
            with c._connection("ro") as db:
                history,active=self._graph(db,r)
                try:
                    if j.pending is not None:raise ContractError("LOCAL_COMMIT_HOLD")
                    j.recheck();j.check(db,r)
                    if anchor is not None:
                        if anchor.pending is not None:raise ContractError("LOCAL_COMMIT_HOLD")
                        chain=tc._Chain(anchor.t,r,anchor,journals,tc._UNSET)
                        if r in anchor.participants():
                            # Include every historical/rollback-only participant.
                            chain.check(db,history)
                        else:
                            # Prove nonmembership from pinned anchor AND SQL,
                            # without depending on unrelated resource journals.
                            anchor.recheck(c)
                            actual=tc.projection(db,anchor.t,history)
                            observed={lr.raw(e) for e in actual}
                            prior={lr.raw(e) for e in anchor.events}
                            if (len(observed)!=len(actual) or len(prior)!=len(anchor.events)
                                    or observed!=prior or any(e["resource"]==r for e in actual)):
                                raise ContractError("F_MEMBERSHIP_HOLD")
                            chain._ordered(db,history,anchor.events)
                    view=self._view(db,scope,r,history,active)
                    # Compare exact resource history, not just displayed state.
                    # Anchor scans are sequential, not a global atomic snapshot.
                    rollbacks=tuple(sorted((seq,rd) for seq,(kind,rd) in j.outcomes.items() if kind=="ROLLED_BACK"))
                    stamp=(j.snapshot_sha256,tuple((g,rev,v[2]) for (rr,g,rev),v in history.items() if rr==r),rollbacks)
                    return view,stamp
                except _ERRORS:
                    return _hold("JOURNAL_HOLD"),None
        except _ERRORS:
            return _hold("GRAPH_HOLD"),None

    def inventory_fixture(self,scopes,*,authority):
        """Bounded sequential observations after caller-owned startup/T6.

        All scopes and the role are checked before any journal access.
        Order matches the request, including redacted HOLD entries. This
        tuple is not a globally atomic snapshot or an admission permit.
        """
        if (authority is not self._control._reader or type(scopes) is not tuple
                or not 1<=len(scopes)<=8):
            raise ContractError("UNAUTHORIZED")
        resources=tuple(self._scope(s,authority) for s in scopes)
        if len(set(resources))!=len(resources):
            raise ContractError("F_INVENTORY_SCOPE")
        return tuple(self.observe_fixture(s,authority=authority) for s in scopes)

    def observe_fixture(self,scope,*,authority):
        r=self._scope(scope,authority);c=self._control
        # No global lock set: T first then sorted R for each existing chain,
        # followed by a final resource-only snapshot. An unknown membership
        # (even on a different pinned T) is conservatively HOLD for this view.
        stamp=None;view=None;paired_rollbacks=set()
        try:
            for t in c._tournaments:
                deadline=time.monotonic()+2
                with ExitStack() as stack:
                    anchor=stack.enter_context(tc._anchor(c,t,deadline))
                    if anchor.pending is not None:return _hold("JOURNAL_HOLD")
                    resources=sorted(anchor.participants()|{r}) if r in anchor.participants() else (r,)
                    journals={v:stack.enter_context(lr._journal(c,v,deadline)) for v in resources}
                    current,mark=self._snapshot(scope,r,journals[r],anchor,journals)
                    if mark is None:return current
                    if stamp is not None and (stamp!=mark or view!=current):return _hold("OBSERVATION_CHANGED")
                    for _,kind,event in anchor.outcomes:
                        if event["resource"]!=r or kind!="ROLLED_BACK":continue
                        key=(event["resource_sequence"],event["resource_receipt_sha256"])
                        if key in paired_rollbacks or key not in mark[2]:return _hold("JOURNAL_HOLD")
                        paired_rollbacks.add(key)
                    stamp,view=mark,current
            with lr._journal(c,r) as j:
                current,mark=self._snapshot(scope,r,j)
                if mark is None:return current
                if stamp is not None and (stamp!=mark or view!=current):return _hold("OBSERVATION_CHANGED")
                # A resource-only rollback has no stored domain tag. Without
                # a matched tournament receipt it is indistinguishable here
                # from loss of rollback-only membership. Do not claim absence.
                if set(mark[2])!=paired_rollbacks:return _hold("JOURNAL_HOLD")
                return current
        except _ERRORS:
            return _hold("JOURNAL_HOLD")
