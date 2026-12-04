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
