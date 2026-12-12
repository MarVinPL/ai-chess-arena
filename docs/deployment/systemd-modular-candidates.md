# #584 stage 2 — modular systemd candidates and host preflight

Source/isolated fixture scope only. Existing installed configuration is
unchanged; operational NO-GO. Do not copy these examples into any actual
systemd unit search path. Do not clear the blocking sentinel to test a
real service. No daemon reload, enablement, process launch, new mount,
bind mount, release materialization, credential read or database change.

## Candidate separation

deploy/systemd/candidates/api-base.service.example records the
observed API sandbox and lifecycle baseline plus explicitly read-only
/opt/ai-chess-arena and the existing absolute SQLite path. Preserve debian:debian, simple service, on-failure,
restart 5s, SIGTERM/control-group and 90s start. The blocked candidate uses
the tracked API stop budget of 1960s. server.py allows 1930s for worker
shutdown and 5s for the broker thread join. Cancellation and broker shutdown
also take time. Actual drain remains unqualified. The observed legacy
timeout stays at 30s in the historical comparison.
Keep the exact two observed writable data paths, private tmp/devices,
ProtectSystem=full, ProtectHome=read-only, NoNewPrivileges, kernel and
cgroup/clock/hostname protections, restricted syscall architecture
and address families, SUID/SGID/personality/realtime restrictions,
managed-model exclusion, journald and umask 0077. No writable bind
mounts or runtime-directory creation. Explicit empty AmbientCapabilities preserves the observed absence
of ambient capabilities. No replacement of capability bounding
policy, unknown environment semantics or the protected 90-consolidated
drop-in. Required auth.env is a reference only; presence, permissions,
contents, LoadCredential and full effective equivalence remain unknown.
No credential value, host UUID or actual runtime path pin in source.
The template intentionally does not reconstruct the unreadable drop-in
or assume either the optional historical runtime-process.env or
PYTHON* values are effective. Do not silently drop such settings in a
future installed unit: reconcile them under separately approved review.

40-api-release.conf.example is a deterministic fragment for the proposed
immutable release layout /opt/ai-chess-arena/releases/<full lowercase
40-hex source SHA>. Only substitute an exact nonzero full SHA into
the exact versioned example. ExecStart resets the base placeholder
and names runtime/bin/python and server.py under that same verified
release; WorkingDirectory and RequiresMountsFor bind the same path.
No arbitrary arguments, interpreter path, current/previous symlink,
legacy .venv, shell or % expansion. Stage 4 will select and protect
the actual release through #583/#585; this fragment does not read or
change selectors. The base has no Install section and an intentional
ExecStartPre=/usr/bin/false that the release fragment never resets.
This is a non-startable source candidate, not an installed preflight
hook. There is deliberately no command-line invocation accepting
untrusted pins and no automatic start or install mechanism.

40-light-development-mount.conf.example belongs solely to the proposed
logical light-development consumer (#586), not a newly created service.
Render one fixed allowlisted resource path (SDK or Rustup), or both
in canonical SDK-then-Rustup order, under /data/development;
read-only /data and a separate blocking sentinel pending actual
controller and unit-view qualification. No additional write allowance,
bind or dependency for API, registry, existing supervisor, preview,
phone E2E, Agent Browser or runners. No heavy build policy extension,
new global job authority or #600 changes. These candidate fragments
are not intended to be combined into one API unit.

The active SQLite database remains
/var/lib/ai-chess-arena/arena.sqlite3. The exact existing parent write
allowance is preserved, including SQLite journal/WAL/SHM operations.
The source candidate explicitly sets ARENA_DATABASE_PATH to the
existing path recognized by runtime_process_config.py. This is not a
claim of effective environment precedence: EnvironmentFile or an
unknown drop-in can override it, so protected effective review and
actual DB-path qualification remain mandatory. No copying, restore
or migration. Future protected configuration review must
independently prove effective DB path, code/DB pair and permissions;
this template does not by itself prove what DB the application opens.

## Host observation gates

tools/systemd_candidate_preflight.py implements bounded read-only
descriptor observations with independently protected HostPins. Only
the API role and the explicitly selected logical light-development
role are recognized. API rejects data pins, resources and data growth
rather than probing or requiring /data. The selected light role
requires exactly the selected SDK/Rustup directory pins (one or both
in canonical order), distinct root/data
devices, UUIDs and mount IDs, current boot and planned growth/inode
budgets. The caller must establish the pins outside untrusted request
or checkout state; the module neither authenticates the authority
nor discovers and blesses current values.

Reuse #583's actual descriptor-based mount ID, device and block UUID
alias validation. Additionally parse bounded kernel mountinfo
(maximum 1 MiB) and match the exact ID, major:minor, filesystem root
"/", mountpoint "/" or "/data", ext4, and rw mount and superblock
options. Reject duplicate selected ID, stacked mounts, wrong device,
wrong filesystem, missing UUID alias, readonly mount and nested
mounts of the selected roots and development ancestor, including
same-device bind mounts. Other consumers are not enrolled. Open
existing resource paths with O_DIRECTORY/O_NOFOLLOW relative to
the verified /data descriptor; protected root-owned ancestors
(no group/other write or xattrs), pinned leaf inode/UID/GID/mode and
no special mode, world write or extended attributes. Leaf group
write is not treated as immutable; actual authorized writer and
content closure qualification remain #584/#586 gates. Missing or
symlinked /data, resource path or ancestor, foreign or nested mount,
changed inode/mode/owner or invalid observation => refusal; do not
create directories or fallback to root. Reopen /data and selected
resource paths, recheck root/data identity and capacity and boot.
No private UUIDs in tests or public docs. No actual mount
modification or kernel privilege is needed or requested.

Use fstatvfs on root and selected data descriptors, f_bavail*f_frsize
and f_favail. Preserve independent root >=11 GiB after planned growth,
data >=6 GiB or a stricter protected data byte floor after planned
growth if selected, at least 200000 free
inodes on each affected filesystem after planned growth and any
stricter pinned inode floor. Reject negative, boolean, missing or
unknown counters and readonly filesystem. No double-counting root
and data as interchangeable capacity; no speculative reclaim. These
are admission observations, not reservation, quota or a budget
enforcement mechanism. Existing #583 durable reservation and actual
growth/consumer exclusion remain mandatory before any materialization.
No substitution of the earlier emergency disk floor.

## Runtime identity gates

The runtime candidate pins an independently supplied #583 ReleasePin
and exact directory inode, under canonical root-owned, non-writable,
no-xattr ancestors on the pinned root filesystem. Runtime preflight
reuses #583's verified manifest and bounded full release tree checks
(including file type, mode, owner/group, length, SHA-256, mount and
file identity); checks exact origin/runtime/config/DB commitments
against the independently supplied ReleasePin. For this proposed
profile, runtime_sha256 is the same canonical tree digest restricted
to runtime/ (with no excluded root manifest allowed in that subtree).
This is a proposed precise producer/verifier interface for #585:
do not silently reinterpret an existing manifest digest with a
different representation. Require exact regular single-link executable
runtime/bin/python and regular server.py, both inside the verified
release and owned by root, no symlink to the historical .venv.
The fixture helper can use the unprivileged fixture owner, but the
actual public runtime_preflight always uses owner=0. Repeat verified
release tree review, reopen and compare the release root and selected
inode, recheck independent host identity and capacity. No exec,
no application import or version invocation. No live release
hashing was done in this stage. No runtime resource provisioned.

The conservative #583 tree profile (no symlinks, hardlinks, xattrs or
special files; bounded entries/depth/hash size) may reject ordinary
virtualenv layouts. Do not loosen it or copy existing venv without
review. Each pass has its own bounds; repeated full-release and runtime
hashing can exceed one pass's budget. Measure actual host I/O, runtime
closure and compatibility before any live qualification. A pinned
Python file is not proof of ELF interpreter, shared libraries,
stdlib, extension modules, configuration dependencies, actual access
by service UID or actual process identity. None is claimed as complete.
Host-view mount checks are not unit namespace checks: future unit
read-only mounts and all writable aliases, mount changes and safe
stop need independent actual namespace observation. Read-only
checks do not guarantee race-free start or exclusion from other
writers. No result grants execution, deployment, materialization
or deletion authority. Retain sentinel and NO-GO.

## Verification and integration gates

157/157 offline tests: 88 new stage-2 cases and all 69 selected
stage-1/legacy cases (59 stage-1 +10 earlier unit/SQLite checks).
Actual descriptor-relative fixture hashing, mode/inode checks,
statvfs and symlink refusal; mountinfo, UUID/device topology, protected
pin and capacity faults are isolated synthetic inputs, not an actual
mount/boot or UUID qualification. Offline systemd-analyze verify
(systemd 257) of rendered API candidate and a synthetic light
consumer with its mount drop-in, in an alternate temporary root with
synthetic dependencies and executable placeholders, exit 0. No
installation in live unit search paths, generators disabled. This
checks configuration syntax/dependency resolution only, not actual
runtime/service execution or full effective semantics.

Unchanged #583 shared ledger/lock and exact manifest verification.
#584 stage 3 must supply actual protected writer/consumer observation
and quiescence through shared-lock handoff, bounded local stop, host
and unit mount views; no recursive lock from #583 Review callback.
#585 owns independently retained release/config/DB/head commitments
and recovery receipts; agree exact runtime digest producer and
protected pin provenance before using this profile. #586 owns
selected closure and light-task authority; no edits to #600.
Stage 4 will handle actual release-selection/rollback source
contracts with these gates. Existing unknown private configuration,
secrets metadata, drain policy, complete dependency closure,
filesystem capacity and operational proof remain blockers.
No merge, CI trigger, activation, real deletion, resource creation
or paid option in stage 2.

## Consolidation of parallel stage-2 candidates

Two overlapping local implementations were independently prepared from
the same stage-1 HEAD. Retain one source API and candidate directory
only: systemd_candidate_preflight.py and deploy/systemd/candidates.
The alternative source and tests, both pre-consolidation source trees
and shared-document versions are preserved in private SHA-256 checked
operator evidence, not tracked as a competing runtime implementation.
Adopt the explicit SQLite path and empty ambient capabilities,
per-selected-resource rendering and actual descriptor/UUID fault test
from the parallel work. Prefer #583's full release and runtime-subtree
manifest verification over a second two-file verifier, and retain
planned growth, nested-mount checks, and stricter capacity floors.
The real host UUIDs in the alternative draft are not committed:
independently protected UUID pins, not public constants or automatic
discovery, are the contract. All 59 stage-1 cases remain byte-identical.
The two parallel suites are superseded by the consolidated suite,
not mechanically added together. Protected environment, external
runtime closure, live mount/namespace proof and safe handoff are
still unresolved. Only source acceptance is possible at this stage.

## Current storage decision — #581 / #584, 2026-12-11

The owner-set target system reserve is exactly 10,000,000,000 bytes (10 GB).
The current / and /data bind mount share one physical capacity and inode pool;
never add their free-space counters. The existing 11 GiB executable floor and
distinct-device light-development admission checks are preserved, not redefined
by this documentation. The current topology does not qualify that separate-device
profile. Shared-pool admission, actual runtime/observer custody, deployment and
rollback remain unqualified. No threshold reduction, mount changes, unit
activation or operational authorization is made by this source synchronization.

## VPS-11 — blocked SQLite writer isolation experiment (#584)

The separate 50-api-writer and 50-supervisor-reader examples are a pair
for the existing API and runtime supervisor. Both retain an unconditional
failure before startup. The historical base by itself still uses debian.
No host account, mount, ownership change or database migration is authorized.

The candidate requires a dedicated static, non-login arena-api user and
group, with no unrelated processes or supplementary access. Reserve the
identity exclusively for the API, including its existing in-process lease
broker. The supervisor retains UID 0 and uses this group for IPC. Its
protected configuration must pin both API identities to arena-api, keep
the worker distinct and select the same canonical database and quarantine
inside the namespace. Requalify socket, handoff and output ownership.
Do not reuse the historical debian environment or a writable release.

The proposed backing parent /var/lib/arena-private must be root:root 0700,
with api owned by arena-api:arena-api 0700 and the SQLite file 0600.
The existing database path inside both units stays
/var/lib/ai-chess-arena/arena.sqlite3. Bind the entire directory for
journals and WAL sidecars. Only the API has the writable mount. The
supervisor also has a read-only view of the backing path. Require a
root-owned, empty, non-writable destination outside these namespaces.
Never mount over live data. The example checks for a nonempty file only.
Before any migration require independent database identity, integrity,
rollback and sidecar checks, no nested or alternate mounts, no inherited
file descriptors and no surviving legacy consumers. Verify SQLite
read-only access in the actual journal mode. Keep the existing
CoordinatorLock and peer UID checks. SQLite transaction locking alone
cannot reserve a writer identity.

An isolated fixture cannot exclude a privileged process, another process
given the writer's mount, access via process handles, or an unaccounted
consumer. These examples do not grant writers_excluded, consumers_complete,
deployment or execution approval. All operational HOLD remain.
