# Light development anchor: transport contract (3G, #586)

Status: proposed source specification only. No Cloudflare resource, client,
server, signer, deployment configuration or operational authority exists.
Workers Free Active and no payment method were confirmed by the owner's
dashboard screenshot on 2026-12-04; API billing read remains unavailable.
The 3F design review is recorded in PR #600 (comment 7422105573).
This document is the precise proposed protocol for subsequent offline parity
work, not acceptance of external processing of real host data.

## 1. Scope and compatibility decision

Normative source reference: the unchanged Python 3A–3D modules
tools/light_development_contract.py, tools/light_development_evidence.py,
tools/light_development_lifecycle.py and tools/light_development_persistence.py
from 65ca04bca08c5e59809e404dfde136b12426fb7b. Preserve the existing
585 tests. A candidate TypeScript/JavaScript DO must recompute the
authenticated 3C transition using the exact current journal, rather than
trust a client-supplied Proposal or a signed transition_reviewed boolean.
3D checks SHA-256 of exact old/new archive bytes; digest-only transport is
not equivalent. The first parity stage permits **fabricated inputs only**,
including fabricated archive bytes. No live logs, host inventories, keys,
operational observations, archive bytes or private identifiers may leave
the VPS under this decision. Production needs a separate data-disclosure
decision or explicit reviewed split-verification redesign. The latter is
NOT approved here. No real execution can follow from successful vectors.

One proposed front Worker arena-light-anchor, one SQLite-backed DO class
LightAnchor, one separately enrolled fixed store UUID. No caller-chosen
object namespace or dynamic object creation. Owner-approved enrollment,
genesis, rebind, key rotation and manual reconciliation are deliberately
outside the first protocol's runtime API. No reset, release, cancellation,
restore, arbitrary SQL, generic signing or delete endpoint.

## 2. Canonical encoding and bounds

All HTTP requests/responses use HTTPS, POST and application/json, with
no compression, redirects, URL parameters, cookies or multipart bodies.
Read bounded bytes before parsing; reject unsupported content type,
oversize or incomplete body, invalid UTF-8/ASCII, BOM, duplicate keys,
unknown/missing fields, noncanonical serialization, invalid signature
encoding, invalid enum or out-of-range values. No coercion/defaulting.
Canonical JSON is ASCII, Python json.dumps(sort_keys=True,
separators=(",", ":"), ensure_ascii=True, allow_nan=False). Signed
dataclasses include all fields, including null optional fields. Arrays
preserve order; object keys sorted as Python strings; escape Unicode
as Python (including surrogate-pair representation where applicable).
Reject unpaired surrogates and unsupported strings; admitted typed fields
are ASCII or validated separately by their existing Python predicate.
Numbers are exact base-10 JSON integers, no exponent, fraction, -0,
leading zero, NaN, infinity, boolean-as-int or float. Parse integer tokens
losslessly before constructing typed objects; never use JSON.parse with
Number for signed integers and never stringify BigInt as a quoted value.
Proposed wire range 0..2^64-1 for existing nonnegative integer fields;
existing tighter field limits still apply. Reject unsupported values;
no silent conversion. This narrower range is an explicit wire-profile
proposal, not a change to Python semantics. Source parity tests must
exercise 2^53-1, 2^53, 2^53+1, 2^64-1 and overflow.
Hashes: lowercase 64 hex; SHA-1 source SHA exactly 40 hex. UUIDs follow
Python _uuid; no upper-case normalization. Signatures: exactly 128
lowercase hex characters, decode to 64 raw bytes. Binary archive
fields are canonical RFC4648 standard padded base64, decode then
re-encode to verify; no whitespace or alternate alphabet. Hash decoded
bytes, not base64. Empty base archive is null only at revision zero.

Proposed limits: 16 MiB HTTP body (including both base64 archives, exact
journal/typed input and envelope; reject larger combinations rather than
truncate), depth 32, keys per object 128, generic array length 4096,
generic string bound 8 MiB before schema-specific validation. JSON body
bound is a maximum, not a guarantee of CPU/memory fit on Free. Preserve
3A–3D: 512 KiB canonical Pins, 2 MiB Observation, 2 MiB Journal,
4 MiB each archive input (not entitlement per event), 256 input entries,
1024 graph edges, 256 polls, 4096 replay IDs and 128 events per attempt;
4 MiB/16 files total local evidence, 90 days minimum retention/holds.
Do not place raw archive or a whole 2 MiB journal in one SQLite row;
if needed journal snapshot uses 64 KiB chunks, exact ordered length/hash.
Read and verify full exact old/new archive bytes transiently in synthetic
parity only. No durable raw archive, raw request body or sensitive log in
DO. If CPU/memory/body/SQL bounds cannot support a legal Python input,
refuse before mutation and record a parity/availability blocker rather
than claim full equivalence.

## 3. Signed objects and request envelope

Existing source signatures remain byte-for-byte unchanged:
| Object | Signer | Domain prefix (ASCII plus NUL) |
| --- | --- | --- |
| Pins | owner | arena-light-pins-v1 |
| Observation | observer | arena-light-observation-v1 |
| Policy | owner | arena-light-lifecycle-policy-v1 |
| Event | observer | arena-light-lifecycle-event-v1 |
| Seal | storage | arena-light-evidence-seal-v1 |
| CommitReceipt | storage | arena-light-journal-commit-v1 |
| Intent | anchor | arena-light-store-intent-v1 |
| Witness | anchor | arena-light-store-head-v1 |
| View | storage | arena-light-store-view-v1 |

Signature input is prefix + one zero byte + canonical object bytes.
Digest of a dataclass is SHA-256 of canonical bytes (no prefix);
inventory_digest, policy_digest, plan binding and protection_digest use
their exact Python definitions, not a generic replacement. Preserve
type-specific default fields, tuple/list semantics in canonical encoding,
and exact event prefix digest. Plan must be reconstructed using make_plan
and matched to the provided plan. The receiving verifier derives trusted
keys, state, policy and current-head context from the enrolled object,
not from any caller-provided Trust or Context. No supplied trusted flags
can substitute for the independently established boundary.

New transport-only envelope (proposal, does not alter existing signatures):
- request: {body, signature_hex}; body has exactly protocol (integer 1),
  method (one of read/begin/commit, bound to path), store_id, request_id
  (unique UUID), read_challenge (64 nonzero hex), boot_id, writer_epoch,
  expected_serial (integer), expected_head_sha256, payload.
- request signer: enrolled storage key, domain
  arena-light-wire-request-v1 plus NUL. No additional key, no Cloudflare
  management token on VPS. Domain is separate from signed local View,
  CommitReceipt and Seal. Actual observer/owner signatures still required
  inside payload. Unauthenticated requests cannot mutate/HOLD the store.
- response: {body, signature_hex}; body fields exactly protocol, method,
  store_id, request_id, request_sha256 (digest of request body),
  read_challenge, status (readback/pending/committed/refused),
  head (exact current Head), receipt (typed object or null), reason (bounded
  enum below, null on success). Anchor signs domain
  arena-light-wire-response-v1 plus NUL. Verify TLS peer, complete
  signature and exact request binding, then validate inner typed
  signatures. Non-authenticated errors do not establish state.
- New pending receipt: store_id, request_id, request_sha256,
  previous_head_sha256, pending_head_sha256, pending_serial,
  intent_sha256, boot_id, writer_epoch, issued_remote_ms,
  deadline_remote_ms. Anchor signs arena-light-wire-pending-v1 plus
  NUL. Both times are remote-clock integers, not VPS ns.
- New stage receipt: store_id, pending_receipt_sha256 (digest of receipt
  body), pending_serial, intent_sha256, boot_id, writer_epoch,
  pending_readback_ns, archive_durable_ns, journal_started_ns,
  journal_durable_ns, staged_archive_sha256, staged_archive_bytes,
  staged_journal_sha256, staged_journal_bytes. Storage signs
  arena-light-wire-stage-v1 plus NUL; binds exact pending proof and local
  ordered durable readbacks. Verify pending_readback_ns <=
  archive_durable_ns < journal_started_ns <= journal_durable_ns
  within the original local intent window. No local staging before
  fresh pending readback; stage proof is still a signed claim, not a
  direct observation of disk by Cloudflare. Require exact pending
  receipt signature, locally measured receipt acceptance before staging,
  and matching old/new hashes; receipt-body digest alone is insufficient.
- New final receipt: store_id, request_id, request_sha256,
  pending_receipt_sha256, stage_receipt_sha256, previous_head_sha256
  (pending head), committed_head_sha256, committed_serial,
  intent_sha256, journal_sha256, archive_sha256, archive_bytes.
  Anchor signs arena-light-wire-final-v1 plus NUL. This is NOT a
  replacement for the existing storage-signed CommitReceipt. The local
  writer may issue that receipt only after exact committed anchor and
  durable archive/journal readback; confirm_transition must still pass.
For nested signed object transport use exactly {body, signature_hex}.
Typed body fields are the Python dataclass fields, except new objects
explicitly defined above. A digest of a receipt body is always combined
with independent signature verification; digest alone does not establish
provenance. No user-supplied signer key overrides an enrolled key.

## 4. Operations and mapping

POST /v1/read payload: {lookup_request_id}, UUID or null. expected_serial/head identify the client's
last known head; authenticated read may return a newer independently
current head, never authorize mutation based on client value. Return
readback, actual Head and, when needed, the stored canonical intent and
pending/final receipt plus their exact signatures for lookup_request_id.
Proposed read receipt object has exactly {intent, pending, final}, each
signed object or null; no arbitrary history query. Missing lookup yields
null receipt fields, not proof that a mutation did not occur. A historical
receipt never overrides current Head. Begin success receipt is exactly
{intent, pending}; commit success receipt is exactly {final}. Refusal
receipt is null. The response has a fresh request binding; no prior
response envelope is replayed as a new status read.
The fresh response binds the new request/challenge. For compatibility
with 3D Witness.observed_ns, do NOT let DO assert VPS monotonic time:
local protected reader measures sent_ns/received_ns, verifies the
remote head/challenge and response, and supplies independently
qualified local context. Existing Witness requires anchor-signed
VPS observed_ns; this is a semantic mismatch, not solved by signing
client-provided time. A reviewed bridge/versioned witness contract
must resolve it before implementation. Until then no claim of
drop-in 3D parity. Freshness bounded by local measured round trip and
remote expiry; no cross-clock numeric comparison.

POST /v1/begin payload exactly:
{operation, plan, pins, policy, context_facts, event, final_observation,
old_journal, base_archive_b64, archive_b64, view, proposed_next_sha256}.
operation is reserve/advance only in first prototype; event and
final_observation signed objects or null as appropriate to 3C.
pins, policy, view are signed objects; plan and old_journal are typed
unsigned bodies checked against the anchored state. context_facts has
challenge, invocation_id, boot_id, now_ns only (local claimed time,
not authority); must match authenticated attempt/observer/pins and
qualified local/remote freshness. Deadline/recovery HOLD transitions
need independent authorization path before real operation; no
client-requested generic HOLD/reset. Reserve has no event; advance
requires exact Event, final Observation only for CLEANED. For a
legitimate authenticated invalid transition, preserve 3C refusal/HOLD
semantics; do not silently treat an arbitrary invalid request as
permission to mutate active state. A HOLD candidate must pass the same
two-phase protocol, with no release. Missing real deadline/HOLD writer
is an operational blocker, not waived. DO recomputes 3C Proposal,
checks exact next digest and archive subject, base/new raw hashes and
3D structural conditions. DO constructs and signs Intent (not caller
provided); local issued_ns/deadline_ns are qualified from the local
clock context, separate from remote receipt time. Atomic CAS of expected
stable head to pending; receipt binds exact committed serial and
intent. Return pending only after durable commit/readback. No archive
or journal write on VPS until matching fresh pending readback.

POST /v1/commit payload exactly:
{intent, pending, stage, view, old_journal, base_archive_b64, archive_b64,
candidate_journal}. intent/pending/stage/view signed objects. Verify exact
pending object and original epoch/boot, stored recomputed candidate
digest, signed stage/view agreement, old/current and staged bytes,
3D commit checks with qualified context and independent remote deadline.
Recheck pending head inside atomic SQL transaction; update current
journal/head, append final receipt payload and request commitment,
clear pending only in same CAS. Return committed after durable readback.
Then local protected writer verifies current readback, issues its
CommitReceipt and evaluates 3D confirm_transition; failure freezes.
Neither response nor review grants launch or release authority.
Synthetic parity harness uses explicitly fabricated trusted context
to exercise original Python begin/commit/recover/confirm_transition;
wire/clock adaptations require separate conformance tests and must
not be advertised as original-function equivalence until proved.

## 5. Concurrency, retries and failure handling

Keep expected serial invariant 2*revision + pending flag. Immutable
journal generations, exact pending intent, uniqueness of request_id,
challenge/invocation tombstones and receipt chain. Verify crypto outside
transaction; inside synchronous SQL transaction re-read exact head,
epoch, deadline and idempotency key before mutation. No awaits inside
transactionSync. Never emit signed success before durable committed
readback/output gates. Do not retry a mutation after lost ACK; read-only
status inspection cannot authorize continuing an uncertain transaction. Store canonical receipt body and request digest
atomically with head. Sign deterministic Ed25519 receipt after readback;
persist/reconstruct exact same receipt on lookup, not a new success for
a different state. If another transaction won, freeze; no auto-retry.
A duplicate identical mutating request has no new mutation; refuse
and require a fresh authenticated /v1/read with lookup_request_id.
Return the stored receipt only via that status read, compare its head
commitment against the current head to classify historical or latest. Conflicting
request ID/body => refuse. Request IDs cannot be silently evicted
while replay is possible. New read challenge per status read, compare
freshness and current head. Never turn uncertain network failure into
automatic commit. After restart change writer epoch; no continuation
of pending. Stable readback with active attempt requires HOLD and
separately approved reconciliation. Pending remains sticky even on
expiry. No fallback to old journal or auto initialization. Missing
independent authority, 429/5xx, timeout, invalid response, mismatch,
capacity or clock ambiguity => stop the owned local boundary using
independent local controller (#584), preserve all evidence and freeze.
No attempt to send signals from DO.

Proposed signed refusal enum: invalid_request, stale_head,
conflicting_request, pending, held, expired, budget, unsupported,
unavailable. Unauthenticated malformed input gets bounded unsigned
HTTP 400/401/413, no head disclosure. Authenticated application
refusal uses signed status/refused, HTTP 409 or 422; capacity/temporary
failure may be unsigned 429/503 and cannot be treated as head proof.
Any unrecognized or contradictory status freezes.

## 6. Time, storage, qualification and limits

Preserve local 5s poll and intent windows, 300/270/30s total/execution/
stop and any stricter effective limits. Remote lease proposal <=5s
in independently qualified remote clock, separate from local ns;
enforce both, no cross-clock conversion. No wall-clock correction
or TTL releases pending. Remote clock regression/uncertainty freezes;
real time semantics and writer epoch durability remain unqualified.
Explicitly include local transport, crypto, remote transactions,
fsync, readback and status roundtrip in 5s budget. If impossible,
operational NO-GO; no hidden relaxation.

Storage proposal: one fixed head row, pending intent, immutable
receipt/request index, replay IDs, bounded journal chunks, enrolled
policy/key pins. Distinct storage and anchor keys plus owner and
observer. Credentials for deployment/restore/owner outside VPS
restore domain; application storage signer cannot administer account.
The independent DO head protects against VPS restore, not correlated
provider/admin rollback. Owner witness remains separately retained.
No rebind/rotation/reset endpoint; #585 must qualify archive manifest,
aggregate storage/retention, actual durable writer and reconciliation;
#584 actual observer, mount requalification and safe stop. Mount ID
change cannot silently re-enroll or drop tombstones.

Workers Free nominal 100k Worker and DO requests/day each, 5M SQL
reads/day, 100k SQL writes/day, 13k GB-s/day, 1 GB per DO/5 GB total.
Free front Worker 10ms CPU, isolate 128 MB; actual DO CPU/time
and end-to-end feasibility need measurements. Provisional candidate
budget: 1 attempt/day, <=129 revisions, 2 CAS/revision, illustrative
5 calls/revision = 645, 1000 total calls/day planning ceiling,
10k SQL writes/100k reads per day, 64 MiB retained remote state.
Includes no assumed entitlement to these capacities; actual daily
usage unknown, index/chunk costs and authenticated/unauthenticated
traffic unmeasured, no unlimited retry. Request/body constraints,
fixed routing and platform limitations cannot guarantee protection
against all public quota exhaustion. Fail closed, no upgrade.
References:
https://developers.cloudflare.com/durable-objects/platform/pricing/
https://developers.cloudflare.com/durable-objects/platform/limits/
https://developers.cloudflare.com/workers/platform/limits/
https://developers.cloudflare.com/durable-objects/api/sqlite-storage-api/
https://developers.cloudflare.com/workers/runtime-apis/web-crypto/

Next gates (offline): resolve exact fresh-witness/clock bridge and
source-level E5/E6 contract; select approved synthetic schema and
golden vectors for all six operations and each 3C transition; exact
integer/byte/signature parity, malformed/oversize decoder, replay,
two contenders, wrong signatures, crash cuts, lost acknowledgement,
stale read, pending expiry, wrong epoch, store/boot rebind and
archive ordering. Compare Python reference outputs, no shortcuts.
No real keys or Cloudflare requests to a newly created resource.
A separately approved synthetic free-only pilot follows offline
qualification, not before. #583 and #506 remain independent. No
operational authorization, CI dispatch, activation or merge to main
in 3G.

## 7. Stage 3H — dual-clock evidence and pending-CAS ordering (source contract)

The additive tools/light_development_clock_bridge.py is the normative
typed synthetic review for this extension. All four 3A–3D modules and
585 tests remain byte-identical; their signature domains, canonical
encoding, thresholds and legacy Witness shape are unchanged. Do not
fabricate a v1 Witness to use a remote head. The four new v2 domains
below version the earlier design-only pending/stage bodies; they do not
accept or reinterpret a v1 signature. The full 3G HTTP request/response
envelope and final receipt are still design only. Request is the typed
binding of an independently authenticated request, not the complete
HTTP body or an authentication implementation.

### Exact evidence objects and signatures

All new objects use the existing Python dataclass canonical bytes.
Field names and types are defined by the module. New integer fields
are nonnegative exact uint64, no boolean substitution. Hashes and UUIDs
use existing validation. Distinct signed bodies:

| Object | Signer | Domain prefix (ASCII plus NUL) |
| --- | --- | --- |
| RemoteHead | anchor | arena-light-wire-remote-head-v2 |
| LocalReadback | storage (protected reader) | arena-light-wire-local-readback-v2 |
| PendingReceipt | anchor | arena-light-wire-pending-v2 |
| StageReceipt | storage | arena-light-wire-stage-v2 |

Request binds store_id, request_id, request_sha256 (exact authenticated
request-body digest), read_challenge, boot_id, writer_epoch, method,
expected_serial and expected_head_sha256. Independently track both the
original begin request and the fresh read request; different request IDs
and challenges. Never trust a request binding merely because supplied
by an untrusted caller. RemoteHead binds Request, exact Head,
independent remote clock_epoch, observed_remote_ms, expires_remote_ms
and pending_receipt_sha256 (zero only for stable state). LocalReadback
binds RemoteHead digest and exact Request, local sent_ns, received_ns,
verified_ns, TLS peer and protected reader claims. The anchor signs no
assertion about when the VPS actually received or verified its reply.
Verify both signatures; matching digests alone are insufficient.

ReadContext provides independently qualified latest serial/digest,
enrolled keys/store/protection, expected request and remote epoch/floor,
current local time and protected challenge/acceptance ledger context.
Neither Trust nor these fields may be populated by trusting the submitted
response. Unused challenge and zero acceptance digests required for a
first review. Local times must be positive, sent < received <= verified
<= now, with elapsed from send bounded by 5s and by the signed remote
validity *duration*. This duration cap is a conservative local budget,
not a mapping between the two clock origins, proof of remote clock
rate, or proof that the remote lease is still live. The actual remote
CAS has a separate time gate. A read may report a later head, never an
older head or different hash at the same expected serial. A bounded
read is a snapshot, not authority to assume that head remains current.

PendingReceipt binds original authenticated begin Request, previous
stable head digest, exact pending head digest/serial, intent digest,
remote epoch, committed_remote_ms, deadline_remote_ms and confirmed
CAS/readback claim. It is issued only after durable pending CAS and
readback by the future protected authority. The fresh pending read
must explicitly expect the exact pending head and carry the digest of
this receipt; its remote time is within the receipt lifetime, its
expiry cannot outlive pending. The signed remote time of the read
cannot precede the claimed pending commit. Local readback must be
after the local intent issuance and within its unchanged 5s window.
The legacy Intent local timestamps remain signed qualified local
context, not independently measured by the anchor.

### Two-stage acceptance, without a legacy Witness

1. review_read validates a fresh response (generic snapshot only).
   review_pending_read additionally authenticates the exact pending
   receipt, independently tracked begin request, original signed
   3D intent, old journal, proposal and raw new archive commitment,
   including exact source structural checks. Only this second
   review can be used as evidence for pre-staging acceptance.
2. Before any local write, future protected storage must atomically
   consume request/challenge and record both exact accepted
   LocalReadback and PendingReceipt body digests after successful
   pending review. The review functions do NOT persist or consume
   anything. ReadContext for continuation requires consumed challenge
   and both independently recorded matching acceptance digests, with
   uninterrupted reader/writer ownership. A generic read or fabricated
   acceptance flag cannot substitute for this protected ledger.
3. StageReceipt binds store, boot, writer epoch, pending digest/serial,
   intent digest, accepted local readback digest, exact archive/journal
   hashes and sizes, and the five timestamps pending_readback_ns,
   archive_started_ns, archive_durable_ns, journal_started_ns,
   journal_durable_ns. Crucial new field archive_started_ns rules out
   starting archive staging before pending acceptance, not merely
   fsyncing it later. Require exact pending_readback_ns =
   LocalReadback.verified_ns, then strict pending_readback_ns <
   archive_started_ns <= archive_durable_ns < journal_started_ns <=
   journal_durable_ns <= signed View.observed_ns <= local now <=
   Intent.deadline_ns. Signed View still has all existing durable
   regular-file, mount/ACL, complete visibility, budget, fsync and
   readback gates. Times and exact bytes must agree with the stage
   and original intent; hash-only evidence cannot replace archive
   bytes. These signed claims do not measure actual fsync or disk IO.
4. review_pending_commit revalidates the consumed acceptance, exact
   signed pending/stage/view and 3D structural/current/staged checks,
   original epoch and local deadline. Separate RemoteClock is an
   independently supplied qualified interval at remote CAS with
   epoch, lower/upper ms, monotonic floor and exact current head
   serial/digest. Lower >= floor and signed remote read/commit times;
   lower <= upper <= min(remote read expiry,pending deadline).
   Require same epoch, current pending head and no clock uncertainty.
   The future remote transaction must recheck head, intent and time
   atomically; this source function does not implement CAS. Remote
   timestamp differences are checked only in the remote domain;
   local ns are checked only in the local domain.
5. Existing final receipt/confirm_transition and actual independent
   readback remain gates; the v2 final-readback/recovery adaptation,
   complete 3C recomputation and wire decoder are NOT implemented in
   this extension. Do not claim drop-in 3D protocol parity. The new
   review result does not include a writable candidate head and
   always has execution_authorized=False, release_authorized=False,
   persisted=False. Invalid, stale or uncertain evidence returns
   HOLD reason, not a persisted HOLD. No automatic retry or commit
   after lost ACK, restart, clock epoch change or uncertain ownership.
   Pending remains sticky. Actual recovery/mount rebind E5 must have
   independent authorization, never reset genesis or erase tombstones.

### Qualification boundary

3H adds no remote clock, network client, server, SQL, durable ledger,
signer, physical observer, timer or storage. The new clock epoch,
qualification interval/floor, latest-head context, uninterrupted
ownership and accepted-digest ledger are explicit external trust
requirements, not authenticated measurements by this pure function.
The same fabricated unused context can be reviewed repeatedly; replay
prevention needs protected atomic consumption. An independently
controlled anchor remains necessary against VPS rollback, with
provider/admin correlated rollback still outside the guarantee.
The combined source test invokes local and remote review contexts
together using fabricated evidence; production must separately
establish each context on its own side, not transmit a trusted local
or remote clock object as authority. Future full verifier must
independently recompute 3C, validate actual request bytes/signatures,
and complete #584 isolated observer/stop and #585 durable writer,
event manifest/retention, journal/acceptance/anchor recovery. No real
data disclosure approved. Free limits and original 5s poll/intent and
300/270/30s remain; no measured latency or CPU qualification.

## 8. Stage 3I — final readback, recovery and E5 rebind preflight (source only)

Independent review of 3H: the pending proof is a bounded normal-path
snapshot, not a proof of the later final CAS. Reusing the consumed
challenge or the historic lease as current authorization is incorrect.
A later read after a lost acknowledgement or restart must not compare
unrelated boot-relative clock origins or re-enter the normal commit
path. Legacy 3D recovery can classify both durable staged objects
without the new archive-start-after-pending acceptance evidence.
E5 remains distinct: a changed mount ID invalidates the protection
digest even if all other filesystem identity fields match.

The additive tools/light_development_recovery_bridge.py preserves all
five earlier modules and their 698 tests and signature domains exactly.
All inputs are typed synthetic evidence. Review results never contain
a writable candidate head or grant execution/release/persistence.
No old v1 Witness is manufactured.

### Final readback v2

PendingProof retains original signed RemoteHead, LocalReadback,
PendingReceipt and Intent, expected begin request and initial protected
read context. StageProof additionally retains original consumed
acceptance context, signed StageReceipt and View, and the original
qualified RemoteClock interval/head at CAS. Signatures are canonical
lowercase hex. Historical contexts are retained claims requiring
protected provenance, not a new source of current trust. StageProof
revalidates 3H with the original context and unchanged protection,
including exact old/new archive bytes; its consumed acceptance differs
from the initial context only in acceptance digests, consumed flag and
nondecreasing local now. This is retrospective evidence review, not
calling a real normal-path commit after restart.

New FinalReceipt (anchor signature domain arena-light-wire-final-v2
plus NUL) binds exact original commit Request, complete StageProof
digest, pending receipt and pending head digests, committed head digest
and serial, intent, new journal and archive SHA-256/length, original
remote epoch, committed_remote_ms and CAS readback confirmation.
The commit request must match original boot/writer epoch and pending
serial/digest. Begin, pending read, commit and current read request
IDs/challenges must be distinct. Recompute the exact expected stable
Head from the pending head and original intent; do not accept an
unrelated later head as confirmation of this transition. Require
the signed final remote time within the original independently
qualified CAS interval. Fresh read in the same remote epoch cannot
predate final CAS; local read in the same boot cannot predate the
historical staged View. Across boot/remote-epoch changes never
compare absolute historical and current timestamps. A fresh read
must still independently pass the 3H current-head, nonce, clock
and local freshness checks. Expired historical lease does not
invalidate a completed transaction, but can never reopen it.

Validate the current View and exact current journal/archive bytes,
absence of staging, and original storage-signed 3C CommitReceipt via
l.confirm, against the independently current committed anchor.
Return COMMITTED_READBACK only for this exact historical transition
and matching current state. The fresh status read and old final
receipt are separate signatures. This does not qualify subsequent
execution even when the final read arrives within the former lease;
there is no normal-path continuation capability. In particular,
a valid committed receipt for an active reservation still requires
HOLD after restart. A missing final acknowledgement or historical
proof cannot be repaired by a new commit. No status-read network
client, final CAS issuer, durable receipt or one-use ledger exists.

### Recovery classification v2

Fresh current remote/local signatures, independent latest head and
signed storage View are always mandatory. Recheck exact current
journal and archive bytes. Stable state with no unclassified staging:
no active attempt -> STABLE_READBACK; active -> HOLD_REQUIRED;
latched HOLD -> HOLD_LATCHED. None releases a slot. Pending with
matching historical pending proof and exact signed intent: absent
or partial stages may be PENDING_INCOMPLETE, not an accepted
partial write or permission to resume. Current durable archive
cannot predate the original accepted pending read; validate ordered
historical times in their original clock domain. For both durable
staged objects, require matching full StageProof and the exact
historical signed chronology. PENDING_VERIFIED still requires
manual reconciliation; no automatic commit. An inconsistent stage,
unknown intent, missing historical pending read (including a crash
immediately after pending CAS), missing complete proof, rollback,
unclassified file or changed protection returns FREEZE. The
independent pending head remains occupied, never silently cleared.
Partial stage classification does not establish first-write order
for incomplete files. No recovery mutation or deletion is defined.
New mount identity is not accepted by ordinary recovery.

### E5: narrow owner-authorized mount-ID-only preflight

New owner-signed Rebind (arena-light-mount-rebind-v1 plus NUL)
binds exact old head and serial, old protection store digest,
new StoreIdentity, separately known previous boot, new boot,
writer epoch, fresh LocalReadback digest, current journal/archive
commitments and expected next journal digest, and a bounded local
authorization window. New observer-signed RebindObservation
(arena-light-mount-rebind-observer-v1 plus NUL) binds exact owner
authorization, new boot/epoch, fresh observation and explicit
no-active-tasks/no-writers, complete visibility, ancestry and
history verification claims. No keys are created or rotated.
Require fresh unconsumed request explicitly expecting the current
old head; old protection remains pinned independently. Require
previous boot != current boot (previous boot supplied by protected
history, not inferred from task payload); only the mount ID of the
mount and directory may change. UUID, device, filesystem/root,
canonical paths, directory inode, owner/group/mode/ACL and keyset
must be identical. New View is signed by storage and qualified
against the new StoreIdentity, while the independent head is
still checked against old protection. Current journal and archive
must exactly match the old head; no staged or unclassified
objects. No genesis/re-enrollment, disk replacement, ACL change,
key change, active attempt, HOLD or pending rebind in this scope.
A completed non-genesis journal and replay tombstones are required.
No-writers is a quiescence claim before any maintenance writes,
not the absence of the exclusive protected inspection path.

Authorization is bound to the exact fresh readback and must be
issued after its local verification, before the signed observer
observation and current storage View, with a maximum proposed
5s authorization window. This conservative online owner-signature
shape is not yet demonstrated feasible for a human-operated
maintenance workflow; do not lengthen it silently. The separate
protected previous-boot pin, current-head read, exclusive ownership,
observer and storage signatures must actually be established in
future #584/#585 implementation. Repeated pure review with fabricated
unused context does not consume any authorization.

Expected commitments for a future distinct maintenance protocol
(rebind_expected, no writable result from review_rebind): old stable
head -> serial+1 pending binding exact owner authorization digest
while retaining original journal/archive/protection -> serial+2
stable head with revision+1 journal (only revision and previous
digest change), new protection digest and last_intent_sha256 equal
to the authorization digest. Retain the same archive commitment,
all replay IDs, last completed digest and old immutable journal
generation. No same-serial change of protection. Before implementing
this protocol, independently qualify atomic authorization/challenge
consumption, signed maintenance pending acknowledgement, durable
maintenance record and ordered new journal/receipt archive,
complete historical manifest/reachability, independent final CAS
with current head/owner authorization and exact post-CAS new-store
readback. Retain the full maintenance receipt chain alongside the
unchanged original archive, account for aggregate metadata and
staging costs. Existing 3D lifecycle transition shape does not
authorize a maintenance rebind: do NOT send these commitments to
ordinary begin/commit. Maintenance pending unknown to normal
recovery freezes, never clears. Post-maintenance CAS confirmation
and reconciliation are not implemented. This preflight is a
source proposal, not an operational rebind or permission to mount.

### Remaining operational gates and ownership

#584 owns actual isolated observer, boot and mount qualification,
quiescence, fail-closed systemd and stop; #585 owns protected
archive, complete event/maintenance receipt chain, actual durable
writer, one-use ledger, retention and reconciliation; no changes
to SQLite application data or deployment. #586 keeps source
contract and migration scope. Independent current anchor, clock
qualification, full 3C independent recomputation, bounded decoder
and cross-language parity, credential separation and measured
Free-tier transaction limits remain unresolved. No real-data
disclosure or Cloudflare backend/resources, activation, merge
or production changes in 3I. Further source work should be
bounded by a consolidated parity/implementation acceptance plan
rather than treated as operational completion.

The E5 preflight result is the separate non-authorizing Review type,
not a STABLE_READBACK recovery disposition. The expected commitment
helper is arithmetic/serialization only, not a validation or mutation
API. 3H's pre-stage review still needs a qualified current local
old-archive View before any real write: the later 3H commit and
3I recovery/final checks verify the old/current bytes but a pending
receipt by itself does not verify physical availability of those bytes.

## 9. Package A / VP1 — executable offline codec

The frozen 3J slice now has an executable implementation, not a server
or a new transition model:

- tools/light_anchor_wire.py: bounded canonical ASCII JSON parser/encoder,
  exact typed decoding into the original dataclasses, Ed25519 verification.
- tools/light_anchor_wire.mjs: independent Node.js implementation using
  BigInt for all wire integers and the built-in Ed25519 verifier.
- tools/light_anchor_wire_schema.py and light_anchor_wire_schema.json:
  explicit registry of the frozen types and signer/domain pairs;
  deterministic schema projection checked by regression tests.
- tests/test_light_anchor_wire.py and light_anchor_wire_node.mjs:
  deterministic reference inputs from the original Python fixtures,
  independently verified by both runtimes. The golden manifest commits
  to the exact reference bytes and body digests, not to live evidence.

The codec accepts canonical ASCII only. Bounds are checked during parsing
before constructing the next container member, with duplicate/unsorted
keys, malformed Unicode, escapes, noncanonical numbers and trailing data
refused. The encoder independently enforces the same bounds; JS Number
cannot be used for a signed integer. Keep the 16 MiB envelope, depth32,
128 keys/object, 4096 elements/array, 8 MiB string, uint64, typed byte and
array caps, and canonical padded base64 with decoded archive <=4 MiB.
The encoded string contents are also capped at 8 MiB; an additional
262144-value allocation guard applies to the whole tree. These latter
guards are explicit supported-wire-profile limits, not a claim that every
possible Python object is supported or that the Free isolate will fit.
Oversize or otherwise unsupported input refuses, never truncates or
requests mutation. Source constraints such as task/resource limits,
5s windows, 300/270/30s and evidence retention are unchanged. Some
out-of-wire-bound observations may need a distinct authenticated HOLD
path; their refusal must not be interpreted as release. B must preserve
the frozen legitimate-HOLD semantics without weakening the bounds.

The exact outer v1 request/response schemas in sections 3–4 are decoded
with the actual v2 PendingReceipt/StageReceipt/FinalReceipt bodies from
3H/3I, not the earlier design-only v1 receipt bodies. Standalone
RemoteHead, LocalReadback, PendingProof and StageProof also have exact
typed decoding and signature verification (embedded proof signatures
checked against independent enrolled keys). Four distinct nonzero
pinned keys select roles from the fixed registry of 16 existing signed
object types plus the two outer envelopes. Never select a verification
key from a submitted body or accept a caller-selected signature prefix.
verify_request/verifyRequest binds the expected method and store;
verify_response/verifyResponse additionally verifies the exact original
signed request, its digest, request ID, challenge, method/store and
v2 pending/final mutation receipt bindings. Signed nested envelopes and
legacy embedded Seal signatures are also authenticated. A readback may
carry historical receipts, not an assertion of their currentness.

The generic canonical byte codec can be reused by a future separately
reviewed Visual Preview profile (#569). This LightAnchor registry denies
unrecognized types and signatures from another domain even if made by
the same test key. No preview operations, keys, namespace, enrollment,
or retirement receipt types are introduced here. Reuse of the codec
does not authorize sharing state/keys or widening LightAnchor. The
preview profile, independently current witness and cross-domain
enrollment/fencing remain future reviewed work.

Structural decoding and authentication are deliberately not independent
semantic recomputation. In particular, they do not prove the truth of
signed flags, reconstruct current Trust/Context, consume nonces, establish
latestness, qualify clocks, compare actual disk bytes or execute a CAS.
Historical PendingProof/StageProof contexts are data, never protected
current authority. B must independently reconstruct Plan and recompute
all 3C/3D/3H/3I semantics, including actual exact old/current/staged bytes,
replay and HOLD. The frozen v1 envelope does not by itself specify the
complete transport/independent retention of every 3I StageProof and
fresh RemoteHead/LocalReadback needed by the integration. A implements
the specified outer shape and standalone proof codecs without inventing
an extra trust-bearing payload or treating an outer readback as the
dual-clock proof. Review this typed interface with #584/#585 before B.

Offline qualification, using existing Python 3.13.5/cryptography 50.0.0
and Node.js 24.23.0, deterministic fabricated keys and data only:
797 original tests unchanged and passing; 10 new pytest cases exercise
509 frozen-reference golden vectors, 13 additional accepted raw boundary
vectors, 63 rejected malformed/wrong-domain/wrong-key/receipt/bounds
vectors, and one legal reference case with two 4 MiB exact archives.
The golden set spans all six operations, each lifecycle event and
persisted phase including authenticated negative-observation HOLD and
completion, all 16 legacy/v2 signature kinds, both outer envelopes and
historical proofs. Integer boundaries include 2^53-1, 2^53, 2^53+1 and
2^64-1. The large case is a real accepted synthetic reference
transaction, with exact base/new bytes and matching archive commitments,
not a new live operation. Maximum exercised signed body envelope
11,202,575 bytes (two 4 MiB archives and ordinary fixture metadata).
One direct fresh-process verification on this host took ~136 ms and
99,520 KiB peak RSS; full parity harness peak 183,676 KiB includes
additional re-encoding and digest comparison. These measurements are
not Worker CPU/isolate memory, full transaction latency, or proof of
fit at independent maxima. The 16 MiB limit is not increased; Free
feasibility and all actual C/D/E/F/G gates remain open.

No Cloudflare backend, SQLite anchor, live keys, network or IO
authority, resource provisioning, installation, deployment or CI
dispatch in A. Required remote CI is deferred to the separately
approved gate in 3J; draft branch source checks are local evidence.

## 10. VP1.1 — versioned proof and HOLD transport

The original v1 envelopes, 18 signature domains and golden vectors are
retained without reinterpreting their bodies. Package A now also exposes
explicit v2 request/response entry points (protocol=2), using a fixed
additional registry, not a caller-selected domain. Select the version
from trusted enrollment/policy; no automatic retry/downgrade to v1.
The four additional domains, each with a terminating NUL, are:

| Wire type | Domain | Enrolled role |
|---|---|---|
| WireRequestV2 | arena-light-wire-request-v2 | storage |
| WireResponseV2 | arena-light-wire-response-v2 | anchor |
| HoldEvidence | arena-light-wire-hold-evidence-v1 | observer |
| AcceptanceEvidence | arena-light-wire-acceptance-v1 | storage |

All existing body16MiB, archive4MiB, depth32, 128 keys/object,
4096 elements/array, encoded string8MiB, 262144-value allocation guard,
uint64, per-type budgets, 5s clock windows and lifecycle/retention
limits remain. This is a separate supported wire profile, not a
general-purpose signing service or new lifecycle model. The same
Python/JS canonical codec and fixed key roles apply. The schema JSON
is generated from the existing frozen types plus exact wire-only
shapes, with no change to the original six dataclass modules.
Visual Preview's separate enrollment/profile remains out of scope.

### 10.1 R1 — authenticated failure transport

V2 ordinary begin carries the same plan, owner pins/policy, event,
optional final observation, exact old journal and archive bytes,
candidate archive, signed View and proposed digest as v1, without
caller context_facts. Reserve still requires no event or final
observation. Advance requires the enrolled observer signature.
Missing/unexpected final observation on an otherwise authenticated
current event is evaluated by the frozen lifecycle, not rejected
merely because CLEANED has no final observation. The protected
review adapter also binds the active attempt, current prefix/next
sequence, pinned policy/pins, observer identity, boot and time before
calling advance. Foreign/stale/replayed or unsupported evidence
does not authorize a HOLD on a different current attempt.

For unsupported/oversize/malformed input or a missing checkpoint,
the independent controller must stop safely without waiting for
the cloud. A separate bounded begin(operation=hold) carries exact
old/new evidence, protected old-pair View, candidate digest and
observer-signed HoldEvidence. It binds store/head/serial, attempt,
pinned policy, boot/writer epoch, fresh begin request/challenge and
bounded observed time; reason is deadline or recovery only. The
request cannot supply a trusted clock, recovery flag or arbitrary
desired hold reason. review_begin_v2 requires independent fresh
signed RemoteHead/LocalReadback, protected ReadContext and lifecycle
Context; verifies old bytes and absent staging; recomputes the
existing check_deadline or recover (recovery only with separate
protected recovery evidence). A matching active attempt and actual
reference HOLD candidate are mandatory. No untrusted invalid input,
unexpired deadline, already held/inactive attempt or uncertain
pending head can create a transition. Preserve tombstones and
completion digest. If pending is uncertain, stop and freeze; do
not overwrite pending with a new HOLD. A returned Proposal is
not durable HOLD; B must independently consume the request and CAS,
C must retain actual bytes and receipts, D must independently stop.

### 10.2 R2/R3 — full proof, protected inputs and final readback

V2 read response carries a signed RemoteHead bound to the exact
original authenticated read body, current head, clock epoch and
pending receipt digest. Pending/Intent presence follows current
head; history lookup optionally carries a historical FinalBundleV2
for the exact requested commit ID, not current authority. The local
protected reader separately signs the existing LocalReadback.

V2 commit carries StageInputV2 plus exact old/candidate journal
and base/new archive bytes. StageInputV2 contains existing signed
RemoteHead, LocalReadback, PendingReceipt, Intent, pre-staging
old View, StageReceipt and staged View; new signed AcceptanceEvidence
binds initial context digest, exact consumed context digest, old
View digest, remote/local/pending/intent and original begin Request
digest, and local accepted_at_ns. There are no supplied initial or
accepted Trust/ReadContext bodies, trusted proposal, or remote CAS
clock in this request. Old pair verification and local one-use
consumption must precede first write. The ordered evidence is
local verified <= old view <= initial review <= consumed time
< first archive write <= durable archive < journal start <=
durable journal <= staged view <= accepted continuation time.
The existing 3H/3I deadline checks still apply.

The adapter tools/light_anchor_wire_review.py calls the actual
frozen 3C/3D/3H/3I functions. Its review_stage_v2 additionally
requires independently retrieved exact original begin/read bytes,
the exact signed acceptance record from the protected ledger,
initial and accepted ReadContext from that authority, previously
independently recomputed Proposal, and RemoteClock obtained by
the anchor at CAS. It compares all bound digests/bytes, validates
old View before staging, reconstructs the consumed context from
initial and accepted time, permits only the original continuation
time advancement and checks the existing _stage_history review.
The result is the original StageProof type, not a new model or
transaction authority. Do not construct these protected arguments
from request data, task data or historical response fields.
Signature verification or matching caller-supplied Python objects
does not prove independent acquisition. Source test fixtures provide
these parameters only to qualify the interface, not their real origin.

A committed v2 response transports the entire original StageProof
and signed FinalReceipt, with exact proof digest, request and
committed-head binding. It must match all signed input components
and acceptance commitments. The anchor must retain the full
proof and final result at its qualified CAS, never take the remote
clock from the VPS. For historical readback, review_final_v2
reconstructs the proof from independently retained commit/begin/read
and acceptance records and historical contexts/clock, compares the
complete proof, checks exact commit binding and calls the existing
final review with a distinct fresh read context, signed LocalReadback,
current View and separately signed storage CommitReceipt. The
original commit ACK may be lost; a fresh distinct read is mandatory.
A valid historical result does not authorize continuation or release.
Do not retry mutations after lost ACK; reconcile read-only.
Retain exact signed envelopes and records, including original
stable read/remote/local, begin, pending read, acceptance and
stage/commit/final/fresh read, independent contexts and actual bytes.
Digest-only history is not sufficient. Avoid duplicating archive
payloads in the proof itself; aggregate retention still needs
qualification in B/C.

### 10.3 B/C/D boundary and local evidence

#586/B: independently reconstruct proposal and contexts, obtain
actual external latest head and remote interval, consume request
and nonce exactly once, transactionally persist pending/current and
complete proof, prove full Python/JS reference-semantic parity.
#585/C: protected old-pair verification before first staging,
authentic independent acceptance record, exact original byte
retention, one-use ledger, ordered durable writer/readback,
immutable history and independently current witness. #584/D:
enrolled observer, protected lifecycle context, actual boot/process
closure and independent deadline/safe stop/recovery facts. No
request can confer any of these authorities. E integrates; F/G
measure actual bounded Free-tier feasibility and operational gates.
No new backend, cloud resources, network, signing or CAS authority
in VP1.1. JS implements transport and signature parity; independent
semantic/transaction parity remains B, not claimed by JS decoding.

Local exact-source tests: 836/836 (807 retained, 29 new). Original
509 golden vectors unchanged; original boundary/negative/max
archive parity repeated. New v2 parity 10 accepted/29 refused.
Existing fixtures exercise read/begin/pending/read/commit/final
and distinct current readback, real reference CLEANED missing final
HOLD, authenticated deadline and separately qualified recovery
HOLD, wrong attempt/key/scope/signature/old version, unsupported
authenticated input followed by independently justified deadline,
context/acceptance/clock and old/new byte substitution. No actual
execution, stop, persistence, CAS, replay consumption or release.
Largest v2 parity envelope exercised 20,961 bytes with ordinary
fixture archives; not a claim of fit at all independent maxima.
The old legal two-4MiB archive case still passes. Free-tier CPU,
memory, 5s full transaction, maximum legal combinations and
aggregate evidence budgets (R4) remain separate acceptance gates.

## 11. Shared-pool storage evidence v2 (#586)

The offline VP1.1 begin verifier accepts the explicit
`reserve-shared-pool` and `advance-shared-pool` operations with
`SharedPoolPins`. Shared-pool advances take `SharedPoolEvent` and
carry `SharedPoolObservation` for final evidence when applicable.
These types use `arena-light-pins-v2`, `arena-light-lifecycle-event-v2`
and `arena-light-observation-v2`, respectively, each terminated by the
existing NUL separator. The lifecycle policy still binds the exact digest
of the signed pins and preserves its domain. The event also preserves
verification of the separately signed seal.

The original operations and signed objects keep their existing domains
and encodings. Each operation selects its own exact shapes, so a request
with mixed evidence versions fails structural or signature verification.
The shared snapshot carries one capacity sample in its root counters and
requires zero in its separate data counters. The trusted observer must
supply the paired mount facts and qualified reservation account. Python
recomputes the source proposal and HOLD using those facts. The JavaScript
codec checks transported structure and signatures against the same schema.
Operational observer, reservation evidence, CAS and execution gates
remain subject to separate acceptance.
