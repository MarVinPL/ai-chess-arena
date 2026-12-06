# Release inventory and retention — Issue #583, stage 1

Status: executable read-only inventory and non-authorizing retention dry-run.
No release directory, selector, reservation ledger, lock file, production
deployment or deletion operation is installed. No dependency on #600,
Cloudflare, the dormant heavy-build controller #506, or withdrawn Admin
Tools #4/#5. Preserve #318 local build-artifact cleanup and the distinct
Visual Preview/GitHub artifact policies.

## Layout and observation

Proposed target /opt/ai-chess-arena/releases/<full lowercase 40-hex SHA>;
protected selectors /opt/ai-chess-arena/current and previous remain #584.
Stage 1 recognizes a materialized staging directory named
.staging-<full SHA>-<32 lowercase hex token>. This is a proposed naming
contract for stage 2, not evidence that a reservation exists. Each directory
entry counts separately, even a staging directory for an existing SHA.
Unknown entries consume observed slots and block the plan. No inference
of a free slot from an unreadable or missing root.

tools/release_retention.py opens canonical absolute directory components
with directory descriptors and O_NOFOLLOW. The base and release root
must be protected against group/other writes and have the same owner,
device and Linux mount ID. Known release/staging directories must also
have that owner, protected mode and the same mount ID; bind mount
substitutions cannot pass simply by matching st_dev. Selectors are read
as links, never followed; only exact releases/<SHA> or exact absolute
in-root target is accepted, and target must be an observed qualified-shape
release. Broken, duplicate, noncanonical or nonlink selectors block
planning. Missing selectors are observations, not proof of no consumers.

Read at most 64 top-level names and at most 32 KiB per manifest, twice to
detect observable changes. No recursive scan, file-tree hashing, backup
read, live service inspection or Git operation. Unknown symlinks, special
files, invalid/writable manifests or directories, and mount crossing
are held. Manifest is first pinned via O_PATH/O_NOFOLLOW and regular-file,
single-link, identity, ownership and mount checks; only the validated
descriptor is reopened through kernel procfs. Compare raw digest and
metadata, re-read inventory/selectors and root identity. Incomplete,
inaccessible, oversized or observably changing inventory fails closed.
Read access may update filesystem atime; no content/metadata mutation
is requested. Linux procfs and a trustworthy kernel are prerequisites.
No claim of a coherent transaction against noncooperating writers,
complete path ancestry ACL trust, mount UUID pinning, nested mount
absence, manifest authenticity or full file-tree integrity.

## Manifest shape (proposed v1)

Exact JSON fields: schema (integer 1), source_sha, tree_sha (40 lowercase
hex), inventory_sha256, runtime_sha256, config_sha256, db_compat_sha256,
origin_sha256 (each nonzero 64 lowercase hex). Source must match
directory name. Strict keys and types, duplicate keys rejected. File
name release-manifest.json. No secret values. These fields are structural
commitments only; #584/#585 must define, generate and independently
verify the complete referenced evidence. A valid-looking file does not
prove origin, tree completeness, runtime immutability or DB compatibility.
A protected external publication ordering (not name or mtime) and exact
snapshot digest must qualify all release entries.

## Dry-run policy

Default target 3; permitted explicit target 3–5; hard limit 5 physical
materialized entries including staging and pinned. Unknown, staging,
current, previous, pins, rollback dependencies and active users are
protected. The caller-supplied Qualification is a proposed interface
for independently established complete manifest, consumer, protection
and writer-exclusion facts, not authenticated evidence. Missing, stale
or incomplete qualification keeps all entries, reports blockers and
returns no candidates. Without these facts the CLI cannot produce
candidates; there is deliberately no command-line option to assert
qualification flags.

Under synthetic complete qualification, keep every protected entry,
then fill remaining target places in independently verified newest-first
publication order. Protected entries count toward the target; if they
alone exceed it, keep them and report retention_target_unmet. Candidate
order is oldest-first among the remainder; protection wins over age,
even if that retains an older release instead of a newer one. More
than 5 observed entries blocks automatic planning altogether and needs
manual reconciliation; a full inventory at 5 cannot admit another slot.
No inferred reclaimed bytes, no actual capacity or reservation claim.
All results have deletion_authorized=False,
materialization_authorized=False, reservation_created=False. A
planning_ready=True result is only hypothetical dry-run policy output.

Offline CLI (no live invocation approved in this stage):

    python3 -m tools.release_retention --base /path/to/isolated/fixture --retain 3

Exit 2 on unsafe/incomplete observation; valid structural observation
exits 0 even with a blocked plan. Always inspect the result flags, not
just the exit status. Test fixtures never reference actual releases.
No user-supplied qualification JSON or mutation switch.

## Remaining stages

2: actual protected common lock and durable atomic reservation before
materialization; count materialized, staging and unmaterialized
reservations without double-counting, verify root/mount/bytes/inodes and
independent 11 GiB root reserve after planned growth. Stage 1 observed
slot count is NOT reservation admission. No real allocations until
separate approval. Avoid expanding the policy to heavy builds.

3: qualified file-tree/manifest verification, current/previous/rollback
and complete active consumer and writer protection, revalidation under
the same lock, crash recovery preserving unknown and partial data.
No TTL-based release or path fallback. Actual cleanup/deletion remains
a separately approved action, not part of stage 1.

4: integrate #584 selectors/handoff and #585 verified code/DB pair and
durable evidence; full acceptance tests and required hosted CI before
separate merge approval. No current/previous activation or production
database change without separate approval. Historical checkouts are
not registered releases merely because of a directory name or Git HEAD.

Test suite: tests/test_release_retention.py, synthetic directory trees,
bounded read-only inspection, policy, malformed metadata, substituted
paths/mount identity, observed races and stale/incomplete qualification.
Mock mount-ID fault injection is not a real bind-mount test. No physical
Worker tests or heavy local builds. No costs.

## Stage 2 — durable reservation and capacity admission (source / fixture only)

The additive tools/release_slots.py implements the protected local
transaction. Stage 1 scanner/planner and all 86 tests are unchanged.
The retention target is still 3–5; the hard physical+reserved limit is
5. A target of 3 is not a second hard admission cap. A reservation is
not permission to materialize, publish, run or delete anything.

### State and ownership

Proposed, not provisioned: the fixed sibling directory
/opt/ai-chess-arena/slot-state, private mode 0700, same owner and exact
mount as the release root. It contains only preprovisioned single-link
regular mode-0600 files lock (empty) and reservations.jsonl. No creation,
truncation, replacement, reset, rotation or removal API. Independent
protected Pins must bind canonical base path, effective trusted writer
UID, directory and both file inode identities, root and release device,
mount ID and block UUID, current boot and unique ledger ID, and
any stricter capacity floors. Do not derive trusted pins from untrusted
request parameters or discover and accept a substitute state directory.
Path ancestry/ACL, trusted kernel procfs and block-device UUID alias,
protected provisioning, all writer participation and absence of external
mutation remain deployment prerequisites, not established by this module.
A compromised privileged owner, storage rollback or removal of complete
log suffixes is outside this stage's protection guarantee; the hash
chain detects malformed/inconsistent records but does not independently
prove the latest tail. Stage 3 must establish recovery and trusted
current state, not silently initialize or truncate. No Cloudflare or
global job authority dependency.

The schema-1 header is canonical ASCII JSON + LF, binding ledger ID,
base/releases/state inodes, release device/UUID/mount ID, root mount
and boot. It is an expected preprovisioned header, never auto-written
by reserve(). Every record is canonical JSON + LF with previous record
SHA-256 (first uses header bytes), exact request {token,sha,bytes,inodes},
inventory_sha256 and retain. Tokens are nonzero lowercase 32 hex, SHA
nonzero lowercase 40 hex, budgets positive exact integers up to 2^63-1.
Reject duplicate token or SHA, malformed/unknown schema, noncanonical
bytes, partial tail, missing/empty/oversized ledger (64 KiB cap) or
more than five records. Header binds boot and mount epoch: after reboot
or mount change even refreshed pins cannot implicitly continue it.
No maintenance rebind or reconciliation mutation exists yet.

### Transaction

Open directory descriptors without following path symlinks. Check
actual device/mount ID and independently pinned UUID alias resolving
to a block device whose rdev matches filesystem st_dev. Fail closed
if alias is unavailable (no fallback); real host compatibility is
unqualified. O_PATH pins regular state files before reopening the
validated descriptor via procfs. Compare current path and descriptor
identities; no lock-file creation/unlink. Hold nonblocking exclusive
flock on the pinned lock inode for the entire transaction. This is
advisory exclusion between cooperating local writers only; no
reservation across multiple uncoordinated writers is claimed.

Under the lock read and validate ledger, scan inventory, require
exact stage-1 qualified snapshot including manifest, consumers,
protection and writer-exclusion facts. These are independently
established inputs, not authenticated by this source. External
consumer/manifest qualification and effective exclusion must hold
through the operation; matching inventory digest alone does not
prove no new consumer. Unknown/missing/stale facts refuse. Count
every physical entry plus outstanding reservations without a matching
exact staging name .staging-<SHA>-<token>. Matching staging consumes
one slot, not two; its entire planned growth is still reserved.
Unregistered staging, a final SHA coinciding with an outstanding
reservation, unknown data or overflow blocks admission, with no
implicit publication/transfer/release. Refuse when occupied >=5 even
if dry-run lists rotation candidates. No speculative reclaimed space.

Preflight uses fstatvfs on actual root and release directory descriptors:
f_bavail*f_frsize and f_favail (not total/free privileged blocks);
reject unknown or read-only filesystem. Sum all outstanding positive
byte/inode budgets, including the new request and full budgets for
staged releases, plus proposed conservative 64 KiB and 2 inodes of
ledger/metadata headroom. If same device, root and release checks
both include aggregate planned growth; preserve >=11 GiB on root,
>=200000 free inodes and any stricter pinned release floors.
If distinct devices, preserve independent root >=11 GiB and root
inode floor, release >=6 GiB and >=200000 inodes plus growth, or
stricter configured floors. These are conservative admission checks,
not actual filesystem quotas or guarantees against external disk use.
Actual writer enforcement of budgets and bounded metadata overhead
remains required. No heavy build authorization.

Recheck pins, state paths, inventory and exact old ledger, and sample
capacity again immediately before append. Perform a single O_APPEND
write to the existing log; reject short write without retry. fsync
file AND parent directory; recheck pins, exact full byte readback,
inventory and capacity. Only then return Result with the exact
reservation digest and occupied count. All materialization, deletion
and execution authority flags remain false. A complete unacknowledged
record is counted on later inspection; retry of same token/SHA refuses.
A partial record fails closed, is not repaired or truncated. No TTL,
automatic cancellation/release or retry. A failure before writing
does not consume a slot; after a write the caller must inspect the
ledger rather than infer absence from an exception. Process exit
releases flock but does not delete a record. A valid subsequent
distinct reservation can proceed if the entire ledger and current
preflight still qualify; no automatic continuation of the uncertain
request. Future real materializer must revalidate under the same lock,
and a separate stage-3 handoff/recovery protocol is mandatory.

### Verification and limitations

tests/test_release_slots.py uses isolated preprovisioned fixture
directories, actual Linux descriptors/flock, append/fsync/readback,
actual fstatvfs for the same filesystem and real cross-process
contention and process exits at four write boundaries. UUID alias
evidence and separate-filesystem/capacity/error faults are synthetic;
no actual mount, block device, production ledger or power-loss test.
154 tests total (86 unchanged stage 1 +68 stage 2). A crash after file
or directory fsync is process-loss evidence only, not hardware
durability qualification. Live /opt/ai-chess-arena remains absent.
No resources provisioned for operational reservation, no deployment.
Stage 3 must implement actual protected manifest and consumer proof,
reserved/staging/publication lifecycle, trusted recovery and safe
retention revalidation, preserving uncertain records. #584/#585 keep
selector/rollback and compatible code/DB responsibilities.

## Stage 3 — verified lifecycle, recovery and revalidated dry-run

Source/fixture implementation: tools/release_lifecycle.py. The 154
earlier tests and both modules remain byte-identical. The v2 ledger
uses a distinct schema-2 header at the same protected location, under
the same pinned flock, with the same boot, mount, directory and file
identity checks. The old v1 reserve API rejects this header; the new
API rejects v1. Neither API provisions or migrates state. Do not
deploy v1 or automatically convert an existing ledger. No live CLI.

### Trust and actual verification

An independently retained exact latest ledger SHA-256 is mandatory
for every transaction, not obtained by reading the same ledger and
calling the result trusted. Review is a protected controller callback
invoked repeatedly under the common lock. It binds exact inventory
digest, independently verified source/origin, runtime, configuration,
DB/backup commitments and publication order, active consumers,
rollback dependencies, pins and writer-exclusion/completeness facts.
These last facts require real #584/#585 implementation and protected
provenance; the callback is not a trusted user-facing API, not a
complete process scanner, and does not create that authority. All
consumer starts, handoffs and writers must participate in the agreed
exclusion protocol. No claim of safety against an uncoordinated or
privileged writer. External receipt validation, durable independent
head custody and approved manual adoption after lost ACK remain gates.

In addition to the stage-1 structural scanner, actually open and hash
the release tree relative to pinned descriptors. Verify exact manifest
bytes and all independently pinned commitment fields; verify the
materialized inventory digest over canonical sorted depth-first rows
for the root, directories and files, including relative path,
type, mode, UID/GID and regular-file length/SHA-256. The root manifest
is excluded from its own tree digest and checked separately. Reject
symlinks, hardlinks, special files, special mode bits, extended
attributes (including ACL/capability data), unsafe names, unexpected
owner/writable mode, mount crossings and observable substitutions.
Conservative v2 profile: at most 16384 entries, depth 24, 512 MiB
logical file hashing per tree pass; account staged usage by the sum of
max(logical size, allocated blocks*512) including root, directories
and manifest, and number of inodes. Must fit original reservation.
The byte/inode accounting is conservative observation, not enforced
filesystem quotas. This deliberately does not support all possible
legitimate release layouts (links, xattrs or larger trees). Such
layouts fail closed pending separately reviewed manifest extensions.
Multiple passes and multiple releases can cost much more than one
512 MiB pass; never treat these caps as approved live I/O budgets.
Runtime and origin digests are independent external pins, not proof
that runtime code or SQLite backup was itself read by this module.

### Lifecycle and crash behavior

v2 is append-only canonical JSONL, LF, 64 KiB total and at most
128 events. Each record binds the previous record SHA-256, event,
exact request/token/SHA/byte/inode budgets, observed identity and
manifest where applicable, inventory digest and exact Review digest.
No deletion of tombstones, truncation, expiry, rotation or reset.
Keep unique tokens for the entire history. Cancelled or retired
SHA may be reserved again only with a fresh token and qualified
physical state. Reject overflow or unrecognized state.

- reserve: actual atomic append under lock after fresh qualified
  inventory, aggregate capacity and independent 11 GiB root reserve.
  No automatic credit for hypothetical cleanup. All outstanding
  reservation budgets remain charged, including matching staging.
- stage: record a fully verified matching staging tree, within
  reserved bytes/inodes, binding device/inode and manifest digest.
  Does not create the tree. Unrecorded qualified staging blocks
  new reservations until explicitly reconciled.
- publish: record only observation of the exact verified staged inode
  at final SHA, with unchanged manifest, matching original budget
  and absence of staging. Does not move the tree or switch selectors.
  A direct unrecorded final SHA, missing staged identity or both
  paths present freezes. Multiple known transition observations may
  be reconciled one event at a time; no automatic continuation.
- cancel: explicit protected approval tied to token and exact current
  head, complete quiescence facts, only unmaterialized reserved phase
  with neither stage nor final present and no pending observations.
  Never cancel a recorded stage or release on timeout.
- retire_prepare: explicit protected approval tied to event/token/head
  and exact independently approved plan_sha256 (four-field retirement
  tuple), only a current candidate in managed published phase, exact
  inode/manifest, no pending observations and no existing retiring slot.
  Reject a second unresolved retirement in both transaction and ledger
  decoder. Records intent, never authorizes or performs deletion.
  New reservation and other retention candidates blocked while
  retirement is unresolved.
- retire_observed: separately approved absence observation for that
  exact prepared retirement. Until observation is durably recorded,
  the slot remains charged even when physical tree absent. A newly
  selected, active, rollback or pinned retirement blocks progress.
  Retired tree reappearance without new qualified lifecycle freezes.
  Existing unmanaged releases may be dry-run candidates but cannot
  be retired via this API without separate enrollment contract.
  No actual deletion or rename function; test fixture renames only.

Each append is bounded, single write, file and directory fsync, exact
readback, rechecked current identity, inventory, qualification and
capacity. A completed but unacknowledged append cannot be retried
or silently adopted: inspect_recovery compares exact independently
retained head under the same lock, returning HEAD_MATCH_REQUIRES_INVENTORY,
UNACKNOWLEDGED_EVENT (one valid complete append after known prefix),
or FREEZE. Neither a matching head nor a complete append proves
operational authority. Torn/corrupt log, rollback, boot/mount change,
ambiguous/unregistered stage, unexpected identity or missing
publication freeze; no reset or rebind. Current readback and manual
reconciliation of authority, full physical state and independent
head still required before any operational action. Local hash chain
alone cannot detect rollback of the independent authority as well.

### Retention revalidation

Compute candidates only after actual verified tree/manifest checks,
complete protected consumer/rollback/pin set and stage-aware slot
accounting under the same lock. Preserve current/previous and all
protected releases. No candidate during observed unresolved
transition or retirement. Dry-run binds its exact ledger head,
inventory, qualification, retention target, disposition and candidate
sequence into plan_sha256. Normalize only Review.retirement to None
for this plan commitment, avoiding a circular digest when an independent
controller approves a prior dry-run. All other Review fields remain
bound. The full event Review digest still includes the exact approval.
The controller must retain the approved Review/plan, not synthesize
an approval from the current plan in its callback. An optional
expected_plan_sha256 causes exact recomputation and comparison under
lock; changes in any bound fact refuse. This optional revalidation
argument remains read-only. The distinct four-field retire_prepare
approval commits to the prior plan, token and head and is checked
against the fresh plan under lock. A legacy three-field prepare
approval, changed retention policy, changed protected review/inventory,
wrong token or replay after ledger advance is refused. The three-field
retire_observed approval remains a separate absence observation.
Neither approval nor a plan hash grants deletion or execution. Recheck capacity and
qualification before returning. Results always deny materialization,
deletion and execution; persisted means ledger event only. A returned
plan becomes historical on lock release; future deletion must have
its own approved atomic revalidation and consumer handoff.

### Test/acceptance boundary

204/204 tests (154 unchanged + 50 added), isolated fixtures. Real
descriptor-based hashing, append/fsync, same-lock exclusion and
synthetic process/manifest/consumer/capacity/crash faults. v2 lost-ACK
and whole-suffix rollback relative to separately retained fixture head
verified; actual protected head custody, backup restore, power loss,
live UUID/mount and actual consumer proof NOT qualified. Retirement
tests simulate absence by rename inside temporary fixture, not delete.
No production ledger, resource, publication, deletion, activation,
or deployment. Stage 4 must coordinate #584 protected runtime
consumer lifecycle, #585 verified compatible backup and trusted
receipt retention, independent head provisioning/reconciliation,
actual budget enforcement, manifest profile compatibility and
required free hosted CI. Full operational admission/retirement
remains NO-GO until these gates pass.


## Stage 4A — focused F1/F2 correction and F3 boundary

No new model or operational API. F1: a second retire_prepare is refused
while a retirement is unresolved, including replay of an invalid
historical sequence of two retirement intents. F2: the prepare approval
must bind the exact prior plan as specified above. No automatic migration
or adoption of historical invalid ledger sequences; no production v2
ledger was provisioned by this work. Existing 204 test cases retained,
with only the retirement approval fixture helper adapted to the tighter
contract. Eleven additional cases (215 total) cover the two reproduced
failures, changed policy/inventory/protection, legacy approval, token,
replay and a cooperating writer's inability to take the shared lock
during review. F3 remains an explicit integration boundary: callbacks
must be read-only and all writers/consumers must actually participate
in the protected lock/handoff protocol (#584). Rechecking a hash cannot
provide exclusion against rogue writers. The final callback test does
not prove actual process visibility, storage immutability or operational
readiness. #585 must preserve authenticated approval/review and current
ledger provenance. No changes to retention limits or capacity floors,
no deletion, activation, merge, CI trigger or deployment.
