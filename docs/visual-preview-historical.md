# Historical WWW import (#601 / #569)

Source-only adapter, one approved artifact, not a capture producer.
No installer, general upload API, CLI to modify the live store, new
service, account, capture, or automatic import/recovery/deletion.
Use only after independently approved source review, provisioning,
split ACL migration, proven first-use and closed-import operational
acceptance per visual-preview-clock.md. Actual SSH activation is not
an ingestion prerequisite: reader/operator stay locked and expired,
no key, listener, relay or active reader/timer, no pending scoped jobs.
Only a historical-import lease authorizes preparation/commit/recovery.
Private-serving leases cannot authorize import, and import leases cannot
authorize reader startup or any successful response.

## Immutable provenance and scope

The only production pin is in tools.visual_preview_historical:
artifact 15655962430, GitHub repository ID 1455990629, run
46974443492 attempt 1 / job 143797861726, PR575, source/build
41fb736cbcb6b68f88c9fc94acf859882f5a7f16, executed workflow
a5cde71013da94eb6f8ed730d254ced258cb1393, original workflow ID
437666506 disabled manually. Source merged tree is in protected main.
Historical source input fingerprint independently recomputed from
78 tracked inputs and recorded runner/browser versions:
60bae05d9aae17ccb6232822242a5b82239174d0dda960657347f2556206e7a1.
Archive size 3010204, original ZIP and manifest digests from the
existing independently accepted LEGACY_RECEIPTS allowlist.
Full v1 receipt pin is compiled into reviewed source, not read from
a submitted ZIP or writable ledger. No new trust in other artifacts.

Capture created 2026-12-02T21:29:01Z; GitHub uploaded
2026-12-02T21:29:10Z, provider expiry 2026-12-09T21:29:07Z.
Effective TTL is the earliest original manifest, capture+retention,
and provider expiry: 2026-12-09T21:29:01Z. No import-relative TTL.
The original images are real application UI with synthetic offline
data, not physical E2E and not Agent Browser capture. Android stays
deferred; no new producer or platform authorized.

## Two separate trust boundaries

1. Network preparation: trusted nonprivileged administrator executes
   the reviewed, pinned release's prepare_candidate(parent) only
   during separately approved real import. Private 0700 owned scratch
   under /data/development, matching pinned data device and mount ID,
   root/data reserves, at least 64 MiB/128 inodes extra data headroom.
   Reuse GET-only fixed GitHub routes, bounded output files in private
   scratch, independent source/run/job/workflow/log authentication
   and exact metadata. No broad listing or inference of complete global
   inventory, no GitHub write, rotate, delete or publisher change.
   Keep the existing restricted gh identity on this side; writer
   and reader receive no token or network access.
   Require qualified LeaseClock throughout. Recheck exact metadata,
   main and disabled legacy before/after bounded archive download
   and extraction. Existing safe ZIP extraction verifies 12 required
   WWW PNG, <=8MiB each <=32MiB total, exact pins, original manifest
   and SHA256SUMS; reject extra/unsafe members. Temporary ZIP removed
   before yielding the extracted candidate and handoff. Context
   manager cleans only its own scratch.
2. Dedicated writer: a separately authorized root administrator
   verifies the exact current release and the complete preparation
   result, then transfers only the candidate's 14 original files
   to a private, approved writer-readable scratch directory on /data.
   No concurrent untrusted writers; use bounded exclusive copies
   and verify exact identity/bytes. Root explicitly approves the
   handoff (not an automatic side effect of download) in
   /etc/arena-visual-preview/import.json, root:root 0644, one
   regular inode, exact root-owned parent 0755, no ACL or symlink.
   Use exclusive .next, file fsync, atomic rename, directory fsync;
   refuse unknown existing files, mixed or interrupted state. No
   grant written by prepare_candidate, and no new system role.
   Handoff schema2: purpose (historical-import), lease_generation,
   artifact_id, manifest_sha256, archive_sha256, main_sha, boot_id,
   checked_tick, lease_deadline_tick. The ticks
   are CLOCK_BOOTTIME ns. checked_tick is sampled BEFORE the last
   provider metadata GET (not after potentially slow checks).
   Same boot/current lease generation/purpose/deadline, exact installed root release
   SOURCE_SHA/current symlink and all pins required. Age <=60s
   inclusive; includes all final checks and transfer, not a new
   lease or extension. No arbitrary clock, receipt, provider URL,
   approval path, store or writer identity accepted. If preparation
   cannot finish in the lease or handoff window, abort and start a
   fresh separately qualified preparation; never refresh timestamps.
   Root trust includes the provenance of the preparation result;
   an arbitrary root-written receipt is not independent proof of
   network authentication. Use current release from approved main,
   reviewed bounded invocation and preserved evidence.

Store.commit_historical(candidate) and recover_historical() require
the fixed dedicated volume, real split Access from the root pin and
writer actor, current root-owned release and a fresh root approval
record. No network in the transaction. Recheck approval, boot,
qualified clock, release and elapsed upper UTC before/after
validation, rename and journal finalization. If root revokes or
lease/approval/TTL expires, fail closed. The short handoff is an
admission authorization only: ordinary reader access subsequently
uses current durable qualified time, not the import approval.
Fresh qualification cannot be derived from unauthenticated wall
time or an expired previous lease. No actual lease or approval
creation is part of this source stage.

## Local contract and journal

Local schema3 receipt: kind historical-github-www, fixed storage UUID
8328e1c0-df66-45a6-a955-93b3ccdb53a1, protected=true and original
complete v1 receipt. No new run/job/execution or local capture.
Store original 12 PNG, manifest.json and SHA256SUMS byte-for-byte,
plus this receipt.json. Exact receipt pin compared canonically
against the reviewed source and original LEGACY_RECEIPTS tuple.
Synthetic v2 remains strictly synthetic. Historical ledger mode
requires exactly one approved receipt and can only be entered
from an independently verified empty synthetic ledger/store.
No mixing, replay, subsequent synthetic commit or synthetic ACL
migration/recovery. No reinitialize or replacement of stable lock.

Reuse stable flock, bounded tree, dedicated mount pin, writer-only
ACL creation, exact split metadata, 1 GiB and 5 series/platform
limits, 48MiB transaction/32 inodes reservation and independent
11GiB/350000 inode host reserves. Store stages and validates full
original bytes with pinned directory descriptors and same-device ACL.
Existing write-ahead previous/proposed ledger+index journal and
fsync/rename/fsync protocol atomically publishes the series; ledger
and index are individual replacements, not one multifile atomic
rename. Any unresolved staging/journal blocks readers. Use qualified
lower UTC for creation/ledger timestamp (including recovery),
conservative upper UTC for TTL and admit/serve. Recheck live approval
and lease after expensive validation and before journal removal.
A revocation can race the last filesystem syscall; no claim of
atomic external revocation with disk I/O. Reader still independently
qualifies every request/chunk. Expired interrupted evidence is
preserved, not recovered or removed.

Explicit recovery only the exact independently pinned historical
transaction, with new fresh provider preparation/handoff if needed,
unchanged old empty ledger, known reachable metadata/stage order,
exact new deterministic index, fully validated candidate and same
volume/ACL. No unknown recovery or automatic cleanup, no expiry
reset; incomplete or expired journal remains blocked for separate
authorized maintenance. A completed protected expired series is
retained and reported, physical deletion remains separately gated.

## Reader, audit and rollback

Shared immutable v1 header validation is separate from permission
to admit or serve. Existing v1 capture/download validator still
requires nonexpired data; local stored-only validator verifies
expired manifest/header, every byte/hash/size/dimension/ACL, exact
checksums and receipt. No artificial clock at capture date. Existing
positive PNG structural proof cache uses exact current bytes, not
authorization. Reader requires qualified private-serving time for historical mode
even on a generic scratch Store; production main still requires
root-pinned reader and PID1 AF_UNIX socket. Dynamic HTML explicitly
labels historical provenance, local relative UUID paths, original
artifact/run link and original source SHA/version/expiry; expired
healthy evidence shown as EXPIRED without PNG links. No raw ledger,
receipt, static index, other endpoints or external resources.
Direct GET/HEAD returns no expired data, qualified upper time
checked during response/chunks and existing bounds unchanged.
Audit historical mode requires qualified time (either explicit purpose,
one unchanged reservation) to report expiry,
never allows further admission or deletion. A missing lease fails
closed, not a wall-clock fallback.

No old reader serving real data after rollback. Before admission,
rollback of dormant deployment/ACL follows existing synthetic plan.
After admission, preserve highest time ceiling and real receipt,
journal/files, disable access and use separately reviewed forward
recovery or explicitly approved maintenance. Synthetic ACL rollback
and recovery refuse historical mode. Never restore an old empty
ledger to discard actual evidence, refresh TTL, or claim retention
physically enforced. After a successful closed import verify original bytes and TTL under
qualified time, revoke the import grant preserving its durable ceiling,
and separately qualify SSH/private serving. On expiry before operational acceptance, stop;
do not resurrect. New real capture remains gated on Agent Browser
acceptance, independent of historical import.

## Acceptance and limits

Tests use synthetic archives/receipts under explicit test pins;
production pins refuse those fixtures. Cover immutable byte
preservation, GET-only fake API qualification, changed provider
metadata, disabled workflow, wrong hash/identity, missing/stale/
changed approval or lease, same-boundary expiry, nonempty/mixed
mode, duplicate, ACL, capacity, journal staging and metadata
interruption, expired/revoked finalization, stored-only validation,
warm cache and actual socketpair GET/HEAD. Existing regressions
preserve ZIP traversal/links/bounds, clock reboot/rollback, ACL,
relay, sandbox and physical capacity semantics. No real ZIP
download/import in CI. Actual provider metadata authenticated
read-only and input fingerprint independently reproduced during
source review; this is not live admission or time qualification.
No repeat heavy benchmark; operational integration/performance
review still required for changed historical path.
