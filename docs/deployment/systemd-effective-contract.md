# #584 stage 1 — effective systemd configuration contract

Read-only baseline observed 2026-12-04, repository main
404c6cf667cf9ac60604b6e132793801440fe395. Source preparation only;
operational NO-GO. Do not install the legacy source unit, this
contract or a drop-in from this document. No production modification,
credential read, restart, enable/disable, daemon reload or migration.
Use the existing systemd/runtime components; no second global supervisor.

## Evidence and limits

Three configuration layers were located for ai-chess-arena.service:
the root-owned 0644 fragment, 90-consolidated.conf (root:root 0600,
unreadable to the audit account), and 95-release-755cfbd.conf
(root:root 0644). Selected nonsecret directives in the readable
fragment/drop-in were inspected; effective properties came from an
explicit systemctl show property allowlist (systemd 257).
NeedDaemonReload=no. The 95 drop-in resets ExecStart and selects
the 755cfbd working directory. Do not reconstruct 90-consolidated
from inference or claim full equivalence: its exact directives,
secret-reference custody and other unobserved properties require
separately approved protected review. No raw Environment, credential
values, env-file contents, process environment, DB contents or
secret material was retrieved. LoadCredential is unprintable in
the observed property interface, not proven absent. auth.env and
runtime-process.env are inaccessible to the audit account; do not
infer their presence or file modes from that access failure.

The following table compares the current tracked source template
deploy/systemd/ai-chess-arena.service with the observed effective
service. Historical README/runbook are evidence of earlier operation,
not current installation instructions.

| Dimension | Source template | Observed effective |
| --- | --- | --- |
| Identity / lifecycle | debian:debian, simple, on-failure, restart 5s | same; active, enabled |
| Code | /home/debian/ai-chess-arena | /home/debian/ai-chess-arena-live-755cfbd |
| Python | historical checkout .venv/bin/python | same historical interpreter path, executing 755cfbd/server.py |
| Stop | SIGTERM, control-group, 1960s | SIGTERM, control-group, 30s; start timeout 90s |
| Filesystem | ProtectHome=read-only, ProtectSystem=full, writable old checkout / BindPaths | same protect flags, no BindPaths/BindReadOnlyPaths, writable /var/lib/ai-chess-arena and managed-models |
| Model isolation | shared model directory inaccessible, llamafile read-only | same effective paths |
| RuntimeDirectory | ai-chess-arena-api, 0750 | empty; mode property 0755 alone creates nothing |
| Secret references | required auth.env, optional runtime-process.env | only required auth.env listed by EnvironmentFiles |
| Sandbox | NNP, private tmp/devices, kernel tunables/modules/logs/control groups, clock/hostname, SUID/SGID, personality, realtime, native syscall architectures | all observed enabled/native |
| Network | AF_UNIX AF_INET AF_INET6 | same set; no evidence of narrower destination policy |
| Logging | stdout/stderr journal, umask 0077 | same |
| Mount dependency | checkout working directory | effective RequiresMountsFor only 755cfbd path; no /data requirement |
| Capabilities | no explicit bounding set in API template | broad effective bounding set, no ambient capabilities; not proof of actual process capabilities |

Observed process identity was consistent with MainPID, working
directory, two argv paths and executable /usr/bin/python3.13.
The historical virtualenv's Python is a symlink; this is not a
verified immutable runtime fingerprint. No environment or arbitrary
process arguments are persisted. Production code SHA 755cfbd remains
the previous documented deployment identity, not independently
rehashed in this audit. Actual DAC/ACL, complete namespace and process
identity, effective capabilities, dependencies and code immutability
remain unqualified. The active unit must not be changed merely to
match historical repository settings.

Physical DB metadata observed: /var/lib/ai-chess-arena/arena.sqlite3,
regular, 0640, debian:debian; parent 0710. No open or read of database
contents. /etc/ai-chess-arena root:root 0700. /opt/ai-chess-arena
and /var/backups/ai-chess-arena absent in the preceding read-only
inventory. Keep the existing active SQLite path and name; SQLite
journal/WAL/SHM need the resolved parent write allowance, not a
writable code tree. Existing helper check_sqlite_writable_path.py
and tests remain applicable. No inferred permission to copy, move,
restore or migrate DB or models.

## Boundaries for modular configuration (stage 2)

Retain API identity and effective sandbox, exact writable data
allowlist, private shared-model exclusion, journald and independent
service lifecycle. Preserve actual functional environment semantics
through protected references, never embed secret values in units,
source, evidence or argv. Resolve unknown reference metadata and
private drop-in differences in a protected review before replacement.
Do not blindly convert EnvironmentFile to LoadCredential: verify
consumer support, required/optional semantics and permission scope.
Do not treat broad observed capability bounding set as required
privilege. Review minimum capability set and actual process policy
separately. No privilege expansion.

Separate base policy from release-specific selector/runtime and
mount-specific drop-ins. Render release selection to exact verified
full-SHA immutable path and runtime fingerprint, no trust in arbitrary
symlink or mutable historical venv. Keep code/selector outside
runtime write access; qualify real dependencies and runtime before
start. Preserve current/previous/rollback protection. The observed
30s vs tracked 1960s stop timeout is unresolved: no silent extension
or shortening. Determine application drain semantics and distinguish
API grace from light task deadline and stop; keep independent bounded
stop for the latter. No unsafe process reuse or two DB writers.
Do not activate the existing root runtime supervisor automatically:
its Type=notify, broker socket, exact zipapp and narrow privileges
belong to the existing runtime subsystem, not a generic deployment
or light-task authority. Its optional production drop-in requires
separate approval and runtime-directory/credential/readiness proof.
The unit is currently not installed. Existing release registry
(active), phone E2E (inactive), Visual Preview and SentinelX/Agent
Browser/runner services retain their separate identities and paths.

Only consumers of selected migrated resources acquire explicit
RequiresMountsFor plus independent UUID/device/mount-ID preflight.
A systemd dependency alone does not establish correct filesystem
identity. /data ext4 UUID is already documented by #582; no new
mount or fallback to root. Do not attach /data to unaffected API,
registry, preview, admin or runner units. Reserve >=11 GiB on root,
preserve all stricter applicable inode/resource floors. Capacity
and actual growth enforcement required before materialization.
No heavy local build or #506 admission.

## Integration contracts

- #583 (merged #605): tools/release_lifecycle.py Review.active,
  rollback, pinned, consumers_complete, writers_excluded must come
  from protected actual observation and an enforceable common
  lock/consumer handoff. A read-only review callback runs under
  #583's pinned flock; do not recursively acquire the same lock
  from the callback. Ensure all process starts, selector switches
  and writer operations honor the shared protocol. Kernel process
  identity, active consumers and no remaining writers must be
  established independently. A returned dry-run is historical on
  lock release, not delete permission. Keep 3 default/5 hard,
  durable v2 slots and independent head; no second ledger. Stage 3
  must resolve the F3 boundary against noncooperating writers and
  avoid stale qualification. Materialization and deletion require
  separately approved actual control; no synthetic authority.
- #585: provide independently verified ReleasePin commitments for
  origin/runtime/config/DB, publication ordering and compatible
  code/DB pair; preserve active DB and backup naming contract,
  private SHA-256/integrity/restore receipts. Independent current
  ledger digest and authenticated reconciliation belong to #585,
  not a value derived from the same local ledger. Missing receipt
  means refusal, no rollback to historical af23d64 by name alone.
- #586 / #600: reviewed wire contract at HEAD 23f64e710b57da8afa203c014aa54c73a83d6780,
  no edits to that PR. Stage D owns protected observer/controller,
  actual selected closure, PID/start ticks/retained pidfd, full
  cgroup/namespace membership, boot/mount and independent local
  deadlines/stop. Observer-signed HoldEvidence binds exact active
  attempt, store/head/serial, policy/boot/writer/request/challenge
  and bounded observed time; independently justified deadline or
  qualified recovery, not arbitrary client HOLD. Stop locally even
  if wire refuses or cloud unavailable. Do not issue new CAS over
  uncertain pending. Retain six approved light operations and
  existing limits; confirm latest interface before implementation.
  No Cloudflare backend, global job broker or production runtime
  activation in #584 stage 1. Visual Preview separate #569 path.

## Offline validation and next stages

tools/systemd_effective_contract.py compares a bounded, explicitly
redacted systemctl property snapshot with the historical observed
legacy baseline. Exact key set, duplicate/unknown/malformed input
refused without echoing values; exact scalar and ordered drop-in
comparison, set equality only for the selected unordered fields,
positive PID syntax but no historical PID pin. No shell, unit parser,
systemctl invocation, filesystem read or configuration mutation.
Do not pass raw systemctl show output or secret fields. Matching
does not authenticate snapshot provenance, resolve environment
semantics, compare every systemd property (including capability
bounding set), prove complete process identity or authorize execution.
The comparator intentionally reports differences even if a future
policy is stricter; it is not a generic security-policy validator.
Observed allowlisted snapshot matched offline. Synthetic tests
include drift, broadened writable paths, extra dependency, missing
or unexpected properties, and non-authorizing results. Historical
source unit and existing regression tests unchanged.

Stage 2: modular templates and bounded offline validation of
runtime/mount/reference policies, preserving actual baseline;
protected unknowns remain NO-GO, no unit installation.
Stage 3: actual protected observation and cooperative exclusion,
bounded process control and integration contracts (isolated fixtures,
no production restart). Stage 4: controlled selector/publication and
rollback state, qualified #583/#585 evidence, fault tests, no live
switch. Stage 5: independent review and required free hosted CI
after separate approval. Each stage requires current HEAD/main and
owner approval. Actual deployment/activation and physical Worker
tests remain separately gated. No costs.

## Stage 2 consolidated source candidates

See docs/deployment/systemd-modular-candidates.md and the single
deploy/systemd/candidates example set. Independently prepared
overlapping local drafts were consolidated with original sources
preserved in private evidence. Exact observed sandbox/data baseline,
immutable full-SHA release selection and #583 manifest checks,
selected-resource mount fragment and independently pinned host
preflight. Keep the explicit non-start sentinel, no installation,
no credential or private drop-in inference. All stage-1 tests retained.

## Stage 3A observer and handoff

See docs/deployment/systemd-protected-observer-contract.md.
Bounded offline identity, membership and STOP fact contracts,
mandatory independent local STOP and explicit #583 shared-lock
and #600 v2 integration boundaries. No new runtime or stop executor.
Actual protected observation, handoff, timer and latch remain gates.

## Current storage decision — #581 / #584, 2026-12-11

The owner-set target system reserve is exactly 10,000,000,000 bytes (10 GB).
The current / and /data bind mount share one physical capacity and inode pool;
never add their free-space counters. The existing 11 GiB executable floor and
distinct-device light-development admission checks are preserved, not redefined
by this documentation. The current topology does not qualify that separate-device
profile. Shared-pool admission, actual runtime/observer custody, deployment and
rollback remain unqualified. No threshold reduction, mount changes, unit
activation or operational authorization is made by this source synchronization.
