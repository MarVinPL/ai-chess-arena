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
