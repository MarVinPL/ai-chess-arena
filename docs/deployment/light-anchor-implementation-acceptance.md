# Stage 3J — frozen implementation and acceptance plan (#586 / PR #600)

Decision 2026-12-04: SOURCE AUDIT PASS / implementation plan ready /
operational NO-GO. This is the finite implementation path, not a new
synthetic model, permission to provision resources, or deployment approval.
Baseline 09016360effe4e99fefbf65e5e9e2919b78f348a; main
89c1a077515125ed984447c4955f585ed381992d. All six Python modules, their
signature domains and 797 existing tests are retained. Earlier ADR and
wire specification remain historical source references. For new work,
sections 7–8 of light-anchor-wire-contract.md take precedence over the
3G draft pending/stage/final v1 bodies; legacy source signatures are not
changed. The outer HTTP request/response v1 envelope remains a proposal
and must bind exact v2 inner bodies, not reuse draft v1 receipt formats.

## 1. Audit ledger and scope freeze

| Stage | Accepted source evidence | Operational gap |
| --- | --- | --- |
| 3A | 139 tests: exact six operations, host/sandbox/completion facts | Actual constraints and protected pin provenance |
| 3B | 147 added: signed pins/observation, declared graph and output | Real ELF/loader/target closure, separate stdout/stderr capture |
| 3C | 176 added: signed lifecycle, stop, replay, HOLD | Independent observer, watchdog, durable acceptance |
| 3D | 123 added: protected two-CAS intent, fault classification | Real independent anchor, fsync, manifest and crash recovery |
| 3E | Architecture review, E1–E8; no source additions | Independent authority, resource/timing feasibility |
| 3F | Owner dashboard Free Active/no payment method; minimal design | Shared daily usage and account/credential custody unqualified |
| 3G | Synced main; bounded canonical wire proposal | Actual decoder, full verifier parity, endpoint and clock integration |
| 3H | 113 added: dual-clock signed pending/stage evidence | Actual CAS/ledger/clock, current old pair before staging |
| 3I | 99 added: final receipt/recovery, E5 preflight | Actual maintenance/reconciliation and anchored protection lineage |

Fresh regression 797/797 on Python 3.13.5, cryptography 50.0.0,
pytest 8.3.5 in existing /data/development/arena-586-python/venv.
Historical manifests 228/228 entries verified across stages and isolated
dependency qualification. No full SDK/Rustup rehash, copy or tool launch.
Proof of fixture acceptance is not proof of kernel facts or durability.
Main and remote branch checked; no duplicate implementation PR found.
No required PR CI run claimed. No physical Worker tests in this phase.

Additional read-only audit findings:
- J1: repeated pure pending preflight accepts identical unused synthetic
  context. The protected atomic nonce/acceptance ledger is required.
- J2: review_pending_read lacks base_archive and current View inputs.
  The actual writer must independently verify exact old journal/archive
  bytes and protected empty staging immediately before any write, not
  infer availability from a remote receipt. Keep the 3H gate as well.
- J3: historical final proof remains valid across clock/boot change,
  but recovery of its active committed attempt is HOLD_REQUIRED.
  No historical receipt authorizes a live step or slot release.
- J4: E5 preflight preserves tombstones and serial/revision commitments.
  Existing historical review requires equal protection digest, so old
  protection cannot simply be substituted after rebind; maintenance
  lineage must retain and authenticate earlier protection identities.
  No ordinary begin/commit or automatic migration of historical trust.
- J5: two independent maximum 4 MiB archives in base64 + one maximum
  2 MiB journal + 2 MiB observation + 512 KiB pins use 15,903,408 bytes
  before other fields/headers within 16,777,216-byte body ceiling.
  This is arithmetic on independent maxima, not a reachable payload or
  proof of fit. Every actual request/response including complete
  StageProof, signatures, contexts and nested fields needs measured
  bounded serialization; unsupported combinations refuse before CAS.
- J6: 129 revisions x 2 MiB journal = 258 MiB logical retained
  snapshots at independent maxima. Not a measured workload or
  authorization to allocate. 64 MiB remote budget cannot assume all
  maximum snapshots fit; 4 MiB local evidence cannot be multiplied per
  event. Account separately for real retained history and metadata.
  If immutable full-history representation cannot fit, refuse before
  reservation; no tombstone/history eviction or digest-only substitution.
- Remaining E1/E2/E3/E4/E7/E8 are hard operational gates. E5/E6 are
  addressed by source preflight/evidence, not by real transactions.

## 2. Fixed architecture and non-goals

One dedicated front Worker (proposed arena-light-anchor), one SQLite
Durable Object class LightAnchor, one fixed separately enrolled store
UUID. No KV/R2/D1/Queues, additional VPS, global admission controller,
Baserow reuse or #506 launcher. Front Worker bounded authentication/
routing; DO independently recomputes 3C transition using anchored state
and authenticated original inputs. No arbitrary Proposal signer, generic
SQL/write/delete/reset/release/restore interface or automatic genesis.
Four distinct keys: owner and deployment/restore management outside VPS
restore domain; observer and storage isolated on VPS, anchor signer
protected in Cloudflare runtime. VPS has application-level signed request
access only. Task has no network or access to any signing key. Protect
deployment/restore against broad admin/runner/MCP custody. Independently
current external state and a fresh authenticated challenge must be
qualified; a read response cannot supply its own trust context. Remote
clock provenance and local monotonic measurement are separate. Whole-VPS
rollback is in scope; correlated provider/privileged-admin rollback
is NOT solved. Owner receipt witness is supplemental, not latest-head
authority. No paid tier, new billing scopes, payment method or upgrade.

Preserve exact operations rust-version, cargo-version, rust-target,
adb-version, aapt-version, clang-version; pinned SDK/Rustup direct
paths, fixed argv/environment, no arbitrary command, proxy, build,
package install or ADB server/device operation. Same TGID threads only;
no unreviewed alias or dependency widening. Host gates: >=2 CPUs,
available RAM >=2560 MiB, free swap >=2 GiB, load1 <=1, relevant
PSI avg10 <=1%, stable samples, refreshed 300s backup clearance,
healthy services/no conflicting consumers. After planned growth, root free
space must be at least 10 GB (10,000,000,000 bytes) and data free space at
least 6 GiB, with >=200000 free inodes and stricter applicable floors.
One task, CPU <=25% one core, memory <=256 MiB, swap 0, <=32 tasks,
private scratch <=64 MiB/4096 inodes; no physical task
block writes. Independently pinned I/O/log/metadata budgets, no
fallback. Keep 5s poll and intent windows, 300/270/30s total/execution/
stop; local independent stop remains necessary when cloud unavailable.

Transport: lossless canonical ASCII JSON and exact integer domains,
all legacy and v2 signature domains retained, strict duplicate/unknown/
missing-field rejection, bounded decoding before constructing objects.
16 MiB proposed envelope maximum, 64 KiB proposed snapshot chunks,
512 KiB pins, 2 MiB observation/journal, 4 MiB each archive input,
256 manifest entries/1024 edges, 512 MiB declared closure (NOT runtime
read allowance), 4096-byte stdout, 256 polls, 4096 replay IDs and 128
events/attempt. These are review bounds, not operational allocations.
Synthetic full-byte transport only until separate disclosure approval.
3D requires exact old/new archive bytes; digest-only redesign is a
new owner decision, not an implementation shortcut. No real host data,
logs, archive, secret or private identifier exported by this plan.

Every normal transition: current committed read + authenticate original
3C inputs -> independent begin CAS and pending receipt/readback -> local
protected current-pair review and atomic one-use acceptance -> archive
start after pending acceptance -> fsync archive file+directory/readback
-> stage journal/fsync/readback -> final CAS with exact pending, intent,
epoch, stage proof, independent remote time/head -> independently current
readback, signed final v2 and original storage CommitReceipt. Local and
remote expiry checked independently. Serial=2*revision+pending flag;
pending and HOLD sticky. Lost ACK: inspect, never blind retry or resume.
No automatic clearing even when fully staged. Sealed complete evidence
before cleanup. Only independently qualified completion can ever permit
release; no pure review return grants it.

## 3. Ordered implementation packages (finite gates)

Each package requires explicit next-stage approval, review of current
Issue/PR/main, exact HEAD and evidence. Keep one branch/PR for each
implementation Issue, no duplicate PR. #600 remains #586's PR; #584 and
#585 must each own their separate work in their own Issue/PR. Do not
merge to main or deploy based on this plan. #583 remains the oldest
open sibling; its release-slot acceptance is separate, not a global
admission dependency. Review it before taking other implementation work.
No need to finish #506 or revive Admin Tools #4/#5.

| Package | Owner | Deliverable and exit gate |
| --- | --- | --- |
| A | #586, existing #600 | Real bounded offline wire decoder/encoder, golden vectors generated from frozen Python reference, exact signed request/response + v2 body schema. Implement only that executable slice first, not another abstract state model. All 797 tests plus decoder parity, malformed input/bounds/domain/uint64 tests; no resource or live key. |
| B | #586, existing #600 | Offline actual independent verifier and SQLite transactional anchor implementation, using A. Recompute reserve/advance including legitimate HOLD; no client-supplied trusted contexts or Proposal authority. Real local disposable SQLite transaction tests (separately approved bounded fixture, not live VPS store), concurrent CAS, immutable request/receipt records, durable readback and replay. No Cloudflare deployment. |
| C | #585, its own PR | Actual protected store/manifest, one-use acceptance and writer epoch, independent old-pair readback before writes, archive-before-journal/fsync/readback, signed receipts and retention. Implement crash recovery/reconciliation contract and exact aggregate budgets, preserve production SQLite code/DB pairing. Use only separately approved isolated fixtures. |
| D | #584, its own PR | Actual isolated observer and bounded PID1 controller, independently pinned input closure/host facts, pidfd/cgroup2/namespace membership, real deadlines and safe stop, modular unit/credential templates and mount fail-closed. No production service restart or live tool launch yet. |
| E | #586 with #584/#585 interface acceptance | Integrate B/C/D under one agreed protocol, independently review actual latest-head acquisition, protected provenance, final receipt and recovery. Implement explicit authenticated HOLD/deadline and manual reconciliation, maintenance rebind or fail-closed operational deferral of rebind. No automatic release/reset; rebind requires distinct maintenance CAS/receipt/lineage/post-CAS verification. Initial enrollment separately qualified, never auto-genesis. |
| F | #586, separate resource approval | One synthetic-only Free Cloudflare pilot of actual A/B/E anchor. Confirm plan, quota/credential custody, threat boundary, deploy exact reviewed candidate only if separately approved; prove real CAS/readback, clock/epoch, crash/restart/rollback behavior and complete limits. No real tool execution or real data. |
| G | #584/#585/#586, separate operational approval | End-to-end protected local control and independent anchor acceptance, actual selected input closure and streams, real bounded sandbox/stop/recovery on approved nonproduction fixtures. Only after all gates and separately approved data-disclosure scope: restricted six-operation pilot, no heavy build/physical Android Worker. Record exact versions, resource/latency/rollback evidence; finalize CI and PR review, separately approved merge. No automatic production activation. |

C/D interfaces must be agreed before B locks implementation to a shape;
actual C/D source may proceed independently after A/B interfaces are
reviewed, but E cannot pass until both accepted. Existing #585 duties
include SQLite online backup, exact naming/manifest, restore on a copy
and separate budgets; active arena.sqlite3 path unchanged. #584 must
not add /data dependency to unrelated production services. #583 retains
3 default/5 hard release slots. #586 later migration of Gradle/Cargo/npm,
worktrees, evidence and two runners remains separately approved and
not completed by this anchor plan; no repeat of 2C/2D SDK/Rustup copy.

## 4. Acceptance matrix and stopping criteria

A: compare actual encoded bytes, digest and Ed25519 verification across
Python and chosen free open-source JS/TS runtime; all six operations and
every 3C phase/HOLD and 3D/3H/3I signature type. Boundary integers
2^53-1/2^53/2^53+1/2^64-1/overflow; no float/boolean coercion, duplicate
keys, malformed Unicode/base64, unknown fields, wrong domain/key,
oversize/depth limits. Reject before allocation or mutation. Measure
max accepted legal shapes, document unsupported bounded combinations
explicitly; no claim of full parity if legal Python input refused.
B: actual transaction tests for two contenders, stale head, replay,
conflicting request ID/body, pending/final atomicity, crash before/
after each durable step and lost ACK. Same-epoch deadline and epoch
change, remote current head provenance, exact 3C recomputation and
complete signed data; no legacy Witness forged. Ledger must consume
challenge and bind exact accepted pending proof; no trust context from
untrusted input. Use deterministic receipts after committed readback.
C: protected ancestry/UID/GID/ACL and exclusive writer, actual fsync
file AND directory and independent readback, local old-pair check before
any stage, no mutable pointer dependence, complete event/receipt/manifest
closure, redaction, 4 MiB/16 files whole attempt, >=90 days retention
and holds, separate metadata/staging/inode budgets, independent offsite
restore. Fault cuts preserve unique evidence, pending/HOLD/replay,
no fallback. Prove retained-generation cost, capacity admission and
no deletion to make space. Verify maintenance record history across
old/new protection and authorized manual reconciliation, not merely
E5 preflight. Mount-ID-only rebind after completed stable non-genesis
store, same UUID/device/inode/path/ACL/keys, owner/observer signatures;
no active/pending/HOLD rebind. If 5s human authorization or maintenance
protocol cannot be qualified, deny rebind and freeze after mount change;
no operational GO requiring unattended recovery until resolved.
D: exact real input closure and TOCTOU protection, separately captured
pinned outputs; actual PID/start ticks/retained pidfd, full membership,
namespace/cgroup2 identity, real effective constraints, stable samples,
timer through stop, no task network/credentials/sudo/escape, no writer
and empty owned cgroup before terminal proof. Safe independent stop
even if anchor unreachable. Prove limits without load-testing production.
E: full sequence on bounded isolated fixtures with actual writer/
observer/anchor interfaces, rollback of local disk and whole VPS
simulated using test snapshots only; stale local state cannot accept
new work against independent latest head. Correlated independent
authority rollback explicitly out of guarantee. No runtime permission
from historical receipts or synthetic contexts; repeated acceptance
and unknown state freeze. Actual recovery/authorized manual resolution
must retain history. No unattended resume after restart.
F: recheck dashboard Free/no payment method and actual account/shared
usage. Public plan limits recorded in 3F/3G: Worker and DO 100k requests/
day each, 5M SQL reads and 100k writes/day, 13k GB-s/day, 1 GB per
object/5 GB aggregate, 128 MB isolate, front Worker 10ms CPU. Verify
current limits before pilot, measure actual DO CPU/duration/memory and
front Worker CPU (distinct). Proposed pilot budget 1 attempt/day,
<=129 revisions, 258 CAS, 645 illustrative calls (5/revision), <=1000
total calls/day including errors/readbacks, <=10k SQL writes/100k
reads/day, <=64 MiB retained remote state. Not measured or guaranteed;
account for all request types, indexes, chunks, failures, retention,
shared traffic and unauthenticated quota exposure. Measure p50/p95/max
end-to-end full transition including network, crypto, fsync, independent
readback; maximum must fit unchanged 5s, not just average. No hidden
retry, extra calls beyond approved budget, upgrade or payment. Stop on
any missing metric, quota/latency failure, unauthorized data, cost,
unknown clock/anchor, or resource/identity mismatch. Report NO-GO.
G: require accepted C/D/E/F reports, no unresolved safety-critical
findings, exact SHA, all 797 + implementation tests and full required
GitHub PR checks on free hosted runners with separate CI approval,
Gitleaks, docs, verified evidence manifests, actual independently
observed end-to-end gates and rollback. Operational approval separate
from source merge; physical Android Worker testing at final project
stage, not as this pilot's substitute.

End condition: all assigned acceptance gates must pass or be explicitly
NO-GO/deferred with preserved blocking semantics. Never lower 5s,
allow real-data disclosure, clear pending/HOLD, change archive semantics,
drop replay/history or weaken observer requirements just to fit Free.
If actual implementation proves infeasible within limits, stop rather
than add more speculative models; owner may separately choose a revised
architecture or defer execution and continue non-execution migration
under existing approvals. No branch churn, resource creation, live
keys, implementation, activation, merge, CI dispatch or costs in 3J.

## 5. Package A source checkpoint (VP1)

The bounded executable Python/Node codec and reference vectors are
implemented in the existing #600 branch, with details in wire contract
section 9. Original six modules and 797 tests retained byte-for-byte;
797 passing plus 10 new tests, 509 golden vectors, 13 raw positive
boundary vectors, 63 negative vectors and a two-max-archive case.
No new abstract lifecycle model. The fixed light-development signature
registry rejects other domains; the generic canonical codec is reusable
but Visual Preview enrollment/retirement remains #569 scope.
Source-only result, not operational approval: review the explicit
allocation guard/supported-shape limits, actual receipt/proof transport
and protected provenance interface with #584/#585 before B. The largest
exercised legal reference envelope is 11,202,575 bytes. A direct Node
verification peaked at 99,520 KiB RSS; the complete parity harness
exceeded 128 MiB RSS. Neither establishes the Free isolate limit or
5s end-to-end feasibility. All original acceptance gates, including
independent verifier/transactional anchor, actual protected writer and
observer, latest witness, disclosure and quota gates, remain unchanged.
No resource, deployment, merge or required CI dispatch authorized.

## 6. VP1.1 interface correction checkpoint

R1–R3 source correction extends the existing bounded codec with
explicit v2 envelopes and four fixed additional signature kinds,
preserving v1 meanings, all 18 original domains and 807 tests.
The original reference lifecycle is unchanged: authenticated
current-event CLEANED without final evidence reaches its HOLD,
foreign event or junk does not authorize mutation; separately
signed deadline/recovery evidence is reviewed against independent
current context and exact old pair, with independent stop retained.
Commit transports signed pre-CAS components without caller context
or clock authority. Existing StageProof is reconstructed from
protected original requests, exact retained acceptance record,
independent contexts, recomputed proposal and qualified remote
clock, then carried complete in the final response/read history.
Fresh readback still requires original commit bytes and storage
receipt. See wire contract section 10 for precise C/D interfaces.
836/836 local tests, including 29 new and 10 accepted/29 refused
v2 parity vectors. No synthetic lifecycle model or backend.
Source correction requires exact-head independent review before B;
actual independent record acquisition, transactional one-use/CAS,
stop and durable writer are still B/C/D gates. R4 actual Free-tier
limits are not established. Required remote CI remains the separately
approved frozen 3J gate. No resource/merge/activation/deployment.

## W1 — workspace documentation mapping (additive, no new package)

W1 records the forward adoption of the shared developer workspace in
development-storage-contract.md and the infrastructure handbook. Existing
legacy checkouts need not be moved; finish or reconcile their tasks in
place, preserve evidence and retire them only after independent
qualification and explicit removal approval. New tasks use the qualified
workspace; no automatic cleanup or relocation is authorized. The
frozen A–G packages and VP1.1, including all 836 existing test cases,
remain unchanged. Source review is not operational acceptance.

| Criterion | Owner / existing boundary | Operational acceptance gate (future) |
| --- | --- | --- |
| WS01 | #586 layout | Canonical development path, no production overlap |
| WS02 | #586 layout, #584 protected boundary | Owner/mode and path ancestry verified, no widening |
| WS03 | #586 ordinary developer coordination | Both authorized MCP clients tested, exclusive task ownership |
| WS04 | #586 role boundary | Existing read/monitor roles unchanged; Agent Browser HOLD |
| WS05 | #586 repository inventory | Qualified common-dir graph, forward adoption; legacy retirement optional |
| WS06 | #586 worktree lifecycle | Isolated task checkout, exact refs and rollback mapping |
| WS07 | #586 Git custody, #585 protected evidence | Local refs/data preserved and bounded restore proven before retirement |
| WS08 | #586 Git preflight | Correct effective identity, Issue/PR/head, no global change |
| WS09 | #586 coordination, #584 protected observer | Cooperative exclusion and independent protected authority kept distinct |
| WS10 | #508 toolchain, #586 selected inputs | Pinned inputs and compatible cache fingerprints, no recopy |
| WS11 | #581/#586 storage, #506 separate heavy gate | 10 GB system floor for #586, separate qualification of one physical pool, stronger gates preserved |
| WS12 | #586 task records, #585 custody | Redacted durable logs, per-attempt binding and retention |
| WS13 | #586 B/E, #585 C, #584 D | Independent reconciliation, sticky HOLD and no blind retry |
| WS14 | #585 protected evidence, #586 review | Exact manifests and independent restore/receipt evidence |
| WS15 | #586 legacy retirement, #585 retention, #583 release slots | Consumer exclusion, verified preservation and separate deletion approval |
| WS16 | #581/#586 scope and A–G approvals | No production change, heavy build, unapproved activation or cost |

W1 source review checklist (all are documentation checks, not authority):

- W1-01: #586/PR #600 remains the existing owner of the light lifecycle.
- W1-02: no new global controller, daemon, database or parallel ledger.
- W1-03: WS01–WS16 map to named owners and future acceptance gates.
- W1-04: one physical capacity pool, distinct mount identities qualified.
- W1-05: #586 system floor of 10 GB (10,000,000,000 bytes) after planned
  growth, with existing data/inode/stronger gates retained.
  W1.3 defines the shared-pool v2 contract. Independent-filesystem scopes
  stay HOLD on the shared pool.
- W1-06: protect common dirs, local commits, legacy evidence and C3.2;
  no mandatory relocation, no retirement before verified restore/approval.
- W1-07: every existing HOLD retained, including Agent Browser, heavy
  builds, automatic cleanup, C3.2 partial acceptance and live anchor.
- W1-08: documentation only; existing source, tests and VP1.1/A–G unchanged.
- W1-09: preserve #581/#583/#584/#585/#586/#506 ownership boundaries and
  reconcile current main/PR changes before publication or implementation.
- W1-10: no execution authorization, migration, production, CI dispatch,
  deployment, resource creation or additional cost.

W1 does not close #586 or any operational gate, alter threshold semantics,
grant a protected signing/writer role to MCP, or supersede packages A–G.

### Shared-pool storage contract v2 — offline source acceptance (#586)

Apply these cases to the existing preflight, signed evidence review and
lifecycle reservation/checkpoint paths wherever each path consumes the
changed facts. The synthetic fixtures are in
`tests/test_light_development_shared_pool.py`. A passing source review
continues to carry no execution authority.

| Area | Acceptance cases |
| --- | --- |
| Root floor | With nonzero root/data growth and an outstanding reservation, projected remaining bytes of 9,999,999,999 refuse. 10,000,000,000 and 10,000,000,001 pass the root floor. The expected residual comes from one filesystem sample. |
| Independent limits | Preserve the 6 GiB data floor with boundary coverage on the distinct-filesystem path. Verify the shared path preserves both byte predicates on one residual, with no summed floor. Test exact and one-below inode floors and a stricter applicable guard. Preserve evidence, scratch and other independent limits. |
| Aggregate debits | Refuse when either bytes or inodes pass an isolated check but fail after aggregate growth and outstanding reservations. Test alias capacity, duplicate obligations, independently verified materialized allocations, and stale or missing reservation facts. |
| Mount identity | Accept the synthetic exact bind in shared-pool mode. Refuse substituted source, wrong filesystem root or backing identity, repeated mount ID, namespace mismatch, symlink, nested mount/overmount and identity drift between sampling or lifecycle checkpoints. |
| Versions and evidence | Refuse modified signed mode, cross-version objects, downgrade, unknown/missing mode and unbound capacity or reservations. Preserve verified legacy encodings, distinct-filesystem behavior and the narrow recovery rebind boundary. Exercise any affected offline encoder/decoder parity. |
| Lifecycle and authority | Refuse before task preparation and keep existing HOLD/STOP behavior at checkpoints where the trusted proof fails. Existing acceptance, role, activation and cost boundaries still apply. |

Passing these cases is a source milestone. Shared-pool execution stays
HOLD pending the applicable operational gates and separate approval.
