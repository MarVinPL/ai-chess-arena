# #584 stage 3A — protected observation and handoff contract

Source and isolated fixture scope. Operational NO-GO. This is a
contract for the existing runtime/controller integration, not another
global supervisor, observer service, launcher, lease or stop executor.
No actual service execution, signals, namespace entry, privilege
expansion, protected key, resource provisioning or live handoff.
Stage-2 failing ExecStartPre remains.

## Source boundaries and pinned interface

Baseline #606 at 65644432522784cac29fc92ca5658facc0ad01b7,
main 404c6cf667cf9ac60604b6e132793801440fe395, #583 merged.
Reviewed the exact remote #600 HEAD
23f64e710b57da8afa203c014aa54c73a83d6780, including
tools/light_development_lifecycle.py,
tools/light_anchor_wire_schema.py and
docs/deployment/light-anchor-wire-contract.md sections 10/11.
The local #586 worktree was not at that remote HEAD. Do not copy
its unreviewed sources, import the unmerged branch, or change #600.
#600 has outstanding synchronization/operational gates; this is
interface review, not B implementation or source merge approval.

Use existing runtime_systemd.py, runtime_systemd_backend.py and
runtime_socket_handoff.py for their existing authorized runtime
subsystem. In particular its existing not-found/empty-control-group
success case is not sufficient for the stricter light STOP proof.
No change to those legacy semantics here; no broad systemctl stop
adapter or generic process-group kill API. A protected adapter must
independently qualify each owned invocation and actual privileges.

## Observer trust and acquisition

Observer/controller code identity, UID/GID, signing role and immutable
policy must be independently enrolled; no signer or process chosen by
request data. The observer remains outside the task's writable and
signal/control boundary. Do not trust data supplied by the workload,
an unprivileged client, arbitrary PID, unit name, cgroup string, log,
environment variable, transport error or user assertion. Protection of
keys and actual capability boundary is a later acceptance gate.

Capture host boot ID, monotonic epoch, exact enrolled invocation,
host PID/start ticks (proc stat field 22), original retained pidfd
and an opaque nonzero SHA-256 handle identity managed by the
protected observer, actual executable PathIdentity, UID/GID and
namespace identities (pid, mount, network, user, cgroup). The
numeric fd and PID alone are not transferable identities. Read PID
from retained pidfd fdinfo; compare proc identity before and after
capture, ensure procfs host view and retained pidfd not exited.
PID reuse, exec replacement or visibility failure => STOP/freeze,
not reacquire a new PID and assume identity. A Pid:-1 field, missing
proc path, disappeared unit or poll timeout alone never proves exit.
Do not persist raw process environment, arbitrary argv, cwd data
or credential values in public evidence.

Pin exact cgroup2 boundary path, major/minor, mount ID, directory
inode and filesystem type, using trusted descriptor-relative checks
and complete mount/namespace observation. Recheck original identity
throughout. Verify the unit's own mount view, selected read-only
resources, all writable aliases, loader/runtime and input closure,
not merely stage-2 host preflight. Unknown/escaped tasks, nested
mounts or any loss of visibility fail closed. No task can delegate
its own cgroup migration, create an unobserved boundary or write
controller policy. Later adapter must demonstrate this using actual
kernel/manager facts, not boolean assertions.

For #600 light profile, compare actual cgroup.procs, cgroup.threads
and cgroup.events, enumerate descendants and check no escaped tasks.
Require exactly the original host TGID with its threads, exact
TID/start ticks, UID/GID and same boundary; leader must be present
with original start ticks. Limit 32 tasks for this profile, 4096
bytes per small kernel record. Read complete bounded records;
duplicate/unknown/malformed data refuses. Confirm repeated coherent
samples; direct cgroup files alone are not a recursive census.
No implicit inference that every Arena API or legacy runtime consumer
is subject to the same single-TGID rule. API census must include
all legitimate and unknown consumers, not discard non-light processes.

## Independent local STOP

Local authority must enforce elapsed monotonic time even if no
network, lock or signing service responds. Use existing #600
reference policy: checkpoints at most every 5 s; execution window
at most 270 s, total at most 300 s, stop at most 30 s, and stricter
owner/credential/lease limits. A stop window never extends the total
deadline. Timers must live outside the workload; deadline, missing
checkpoint, transport refusal/malformed/unsupported input, lost
authority, uncertain pending CAS, input/identity/resource/visibility
change, restart with active or uncertain attempt require STOP and
freeze, independently of cloud HOLD. Start local stop at the bound
or earlier (reference check_deadline uses strict greater-than for
its state transition; do not reinterpret that predicate).
No delay for remote CAS, signing, shared retention lock or recovery
permission. A watchdog must remain able to stop its own qualified
boundary if the shared lock is held or unavailable.

Stop only the exact independently owned invocation using original
retained handle and qualified boundary, never arbitrary PID or
unit or a replacement handle. Manager/cgroup actuation and bounded
escalation require separate source design and acceptance in 3B.
Positive STOP evidence means retained original pidfd exit confirmed,
same cgroup identity, cgroup.events populated=0, complete direct
and descendant membership empty, no remaining writers, complete
visibility and correct original identity. Qualify actual exit code
separately for the existing #600 Stop type; no invented success
code. Missing boundary, no visibility, timeout or lost original
handle stays frozen, not released or cleaned. Repeated stop request
does not extend a deadline or clear a latch. A durable STOP/HOLD
obligation and independent timer must survive loss of transport or
controller restart; this offline contract has no durability or
actuation. No cleanup or restart on the strength of a consistency
check.

## #583 protected common lock and handoff

The only release-state transaction lock is the existing pinned
slot-state/lock and v2 ledger in tools/release_slots._locked and
tools/release_lifecycle.transact. No second release lock or new
ledger. All release writers, selector transitions and consumer
starts/handoffs must actually participate; an advisory lock does
not exclude rogue writers. Observer, PID1 adapter and protected
controller must enforce runtime immutability, complete consumer
visibility and exclusion, not assume a process using a path string
is enrolled. Inspect actual executable, cwd/root, mappings,
open files and writable aliases, service/cgroup identity,
namespace membership and relevant children; account for all
unmanaged or legacy consumers and ambiguous paths. Unknown mapping
or inaccessible scope means refusal, not an empty active list.
The #585 compatible rollback and pinned sets remain independently
qualified, not replaced by the active set.

Under transact's existing lock, protected read-only review_provider
collects/rechecks independently sourced evidence for exactly the
current inventory and head. It must not acquire the same flock
recursively, mutate nested files, start/stop services, or make
network calls that may delay local STOP. Collect only bounded
stable facts or refuse. Map known consumer identities to exact
qualified release SHA; preserve all active releases including
multiple processes using the same release. A legacy consumer outside
the enrolled layout is not silently discarded. Never manufacture
Review.consumers_complete or Review.writers_excluded from a syntactic
mapping check. Stage 3B must demonstrate actual acquisition and
exclusion, including F3 and handoff state. Callback return is not
authority after lock release. Actual selector switch/start/retirement
requires separate protected atomic handoff, revalidation, compatible
backup #585 and operation-specific approval; no auto release, delete
or restart. STOP is independent of this lock; STOP proof can be
reconciled afterwards without inventing a release-state mutation.
Preserve existing retention 3–5 and root reserve 11 GiB.

## Exact #600 v2 boundary (no new domain)

Use the existing Process, Boundary, Namespaces, Member, Sample, Stop,
Event and lifecycle Context types at the agreed #600 version.
3A Boundary's flat namespace fields map to Namespaces; Process
executable_sha256 is only a supplemental digest, not a substitute
for the full existing executable PathIdentity. Member boundary
digest, signed Sample/Event, actual Usage/health/inputs and
independently established Context must come from the enrolled
observer/controller using the existing canonical implementation.
No general-purpose signer, no new wire format or compatibility
claim from matching a subset of fields. No downgrade or caller
supplied clock/recovery authority.

For begin(operation=hold), the existing HoldEvidence fields are
exactly store_id, head_sha256, serial, attempt_sha256, policy_sha256,
boot_id, writer_epoch, request_id, read_challenge, observed_ns,
reason. Use existing arena-light-wire-hold-evidence-v1 plus NUL and
enrolled observer role; reason is deadline or recovery only.
Sign only actual independently qualified evidence bound to the exact
active attempt, current protected head/serial, original epochs,
policy and fresh authenticated request/challenge. Local observed_ns
is distinct from remote_ms. Actual reference check_deadline/recover
and independently sourced lifecycle/read contexts must permit the
transition. A local STOP obligation (including transport failure at
an unexpired deadline) does not by itself permit a remote HOLD.
No arbitrary reason, forged recovery flag, wrong attempt, replay
or uncertain pending replacement. In uncertain pending state stop
locally, freeze, preserve evidence and reconcile #585; never create
a new CAS over the uncertainty. Missing remote response is not proof
of persisted HOLD. #600 B validates reference semantics; #585/C
owns durable receipt/byte/head custody. Recheck exact interface
before integration if #600 advances.

## Offline source tests and next gate

tools/systemd_observer_contract.py is a bounded parser and consistency
contract only: process_stat, pidfd_target, pid_list, cgroup_events;
pinned light identity/membership and direct-record cross-check;
positive stopped_facts; local watchdog obligation; known active
release mapping. It reads no kernel files itself, acquires no lock,
executes no signal and cannot sign or persist. Decisions never
authorize execution, release or HOLD. stopped_facts checks supplied
facts, not actual quiescence. local_decision requires the protected
caller to retain STOP across attempts and supply genuine boot/time,
not accept a client's previously_stopped_or_required value. Unknown
facts stop/freeze. The supplied time-window validator is not a timer
and does not substitute for the existing lifecycle or resource
limits. The mapping helper never produces an operational Review.

275/275 selected tests (118 new, 157 retained) include synthetic
PID/handle/mount/TGID replacement, malformed/oversize records,
missing or mismatched membership, incomplete stop evidence,
independent deadline/transport/pending failure and latch, exact
active mapping and real shared flock on a disposable v2 fixture.
One test reads only its own proc stat; a separate read-only self
pidfd probe confirms local format and live descriptor, sends no
signal and does not prove exit. All previous modules/templates and
tests unchanged. No actual production observation, controller
registration, child/service launch or stop test. No physical Worker
test. Stage 3B: bounded actual protected collector/handle custody and
owned STOP adapter contract/isolated acceptance; explicitly qualify
privileges, real complete process/consumer visibility, namespace
closure, independent timer and durable latch. No production action
without separate approval. Stage 4: selectors/rollback only with
#583/#585 verified handoff. Stage 5: independent review/free hosted
CI. Operational NO-GO.

## Stage 3B — bounded collector and owned-child STOP adapter

tools/systemd_owned_observer.py is a source-only trusted-controller
component, not a launcher, deployed observer, PID1 adapter or general
signal API. It duplicates an already retained original pidfd and
pins the proc directory, checks direct child ancestry, boot/owner
process identity, target, start ticks, all four UID/GID fields,
five namespace inode identities, cgroup path and bounded executable
digest/identity. No numeric PID fallback or reacquisition after
loss. Bounded actual proc records and repeated samples, mountinfo
digest, exact cgroup2 mount/device/inode and direct member records;
reject descendant cgroups and inconsistent members. The digest of
the unit mount view is not verification of the full resource closure.
A stable sample is not an atomic census or proof against transient
escapes, external writers or exec ABA. No inspection of raw argv,
environment, credential material or production process contents.

The latch consumes an independently provisioned private directory
descriptor and exact pinned regular 0600 file "armed". One append,
file and directory fsync, exact readback, inode/device/mount/owner/
mode/link/xattr checks and exclusive nonblocking local custody.
No reset or automatic reuse. Existing nonempty or torn marker refuses
rearm; failed write/fsync cannot acknowledge arming. This is a sticky
armed marker, not a complete durable event journal. It binds the
already observed child, attempt and window: a future launcher must
keep the child nonexecuting until durable arming and watchdog readiness
are confirmed. This module supplies neither that launch barrier nor
an authenticated independent head. Empty marker after failed first
write or correlated storage rollback is not evidence of safety.
No actual provisioning, recovery authority or power-loss proof.

The watchdog holds its own duplicate pidfd, independent of observer
closure and the shared release lock. A protected caller must actually
run the watchdog separately from blocking observation and transport;
checkpoint booleans are internal trusted coordination, not independent
evidence. Local monotonic deadlines, sticky in-memory fault, bounded
TERM grace (at most one second, also limited by remaining total
window), escalation and exit poll. No network, release transaction,
disk write or lookup of a replacement PID on STOP. Positive pidfd
exit is only child exit; failure remains frozen. No release, HOLD,
execution or full #600 Stop authorization. No automatic retry of a
signal denied by the kernel. A watchdog thread is not hard realtime,
and cannot survive termination of its containing controller. Its
retained handle cannot be reconstructed from a disk marker. Separate
protected manager/launcher handoff, independently scheduled watchdog
and crash/restart containment are required before actual task start.
The same-UID fixture is not a security boundary or protected
production identity.

The collector never marks consumers_complete or writers_excluded.
No new #583 Review provider, ledger, lock or writer authorization.
The actual shared flock test shows that STOP of an owned fixture
child does not wait on release transactions. It does not show
enforced consumer participation or global writer exclusion.
Independent enumeration of unmanaged consumers, writable aliases,
open descriptors/mappings and actual protected cgroup/namespace
closure, same retained empty cgroup proof, exit code and #585
provenance remain gates. Existing #600 HoldEvidence domain and
reference predicates unchanged. No wire implementation.

300/300 selected tests: all 275 previous cases unchanged and 25
new. Actual harmless directly owned child proc/pidfd observation,
natural exit, local STOP at fault/deadline and with shared flock
held, observer-close custody, real marker fsync/readback and local
fault fixtures. Cgroup membership files are synthetic; no production
cgroup created, modified or qualified. Escalation ordering and denied
signal are simulated, not production escalation tests. Actual
permission separation, PID1 ownership, durable prelaunch barrier,
controller-failure stop, full visibility/writer exclusion and
independent recovery remain operational NO-GO. Stage 3B bounded
component acceptance is not complete stage-3 handoff acceptance.

## Current storage decision — #581 / #584, 2026-12-11

The owner-set target system reserve is exactly 10,000,000,000 bytes (10 GB).
The current / and /data bind mount share one physical capacity and inode pool;
never add their free-space counters. The existing 11 GiB executable floor and
distinct-device light-development admission checks are preserved, not redefined
by this documentation. The current topology does not qualify that separate-device
profile. Shared-pool admission, actual runtime/observer custody, deployment and
rollback remain unqualified. No threshold reduction, mount changes, unit
activation or operational authorization is made by this source synchronization.

## Stage 3C.1 — local first-cycle sample (#584)

A trusted coordinator can request one prelaunch_sample after the retained
watchdog completes a valid decision cycle. The sample binds the SHA-256
of the durable marker to a local monotonic observation time. The caller
rechecks marker custody around an owned-child sample, checkpoint age,
absolute deadlines and terminal state. A premature, repeated or failed
sample faults the local watchdog. The coordinator must still start the
watchdog or contain the child independently if startup fails.

This point-in-time diagnostic does not establish continued liveness.
A concurrent exit, STOP or controller crash can invalidate it immediately.
No task release, execution permission, durable prelaunch barrier, PID1
handoff, writer exclusion or change to the storage floors. Operational
NO-GO remains in force.

## Stage VPS-6.2 — bounded local START readiness gate (#584)

The coordinator may call await_start_gate with an absolute monotonic
deadline and a cancellation Event. The gate waits for the first valid
watchdog cycle, caps the wait by the existing absolute deadlines, consumes
the one-use prelaunch sample and rechecks cancellation and terminal state.
Refusal faults the watchdog and wakes its independent STOP loop.
This is a local readiness observation, not a durable or atomic execution
barrier. The coordinator remains responsible for independent containment
if the watchdog never starts or fails. Blocking sample I/O is not bounded
by the polling deadline itself. All operational HOLD and existing executable
storage floors remain unchanged.

Local regression evidence from VPS-6.2B: 39/39 observer tests and 522/522
systemd/release tests passed. Seven new cases cover readiness, timeout,
cancellation, fault, ended supervisor, repeated use and late cancellation.
No production qualification, CI dispatch or deployment.
