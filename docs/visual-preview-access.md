# Visual Preview — split storage identity (#592 / 6P.4D.4)

Source-only. No account or real ACL creation, production reader/audit
update, SSH change or activation is authorized by this PR. Existing
installed release and private 0700/0600 volume remain unchanged.

## Contract

Writer remains arena-visual-preview (existing 971:962); future reader
arena-visual-preview-reader has its own static UID and primary GID,
different from writer, operator, root, debian and caddy. Numeric reader
UID/GID are assigned only in a separately authorized deployment. No
supplementary groups or access to operator keys or other services.
The root-owned /etc/arena-visual-preview/access.json (root:root 0644,
single regular inode, no extended ACL, bounded JSON) contains exactly
schema=1, writer_uid, writer_gid, reader_uid, reader_gid. The new reader
and audit startup require this pin, exact NSS account/group identity
and effective actor/groups; no automatic legacy fallback. Reader is
not the operator and never owns the store. Reader service User/Group
changed in source only; sandbox, deadlines, CPU/RAM/tasks unchanged.
Missing/mismatched pin or incomplete migration refuses access.

Use Linux POSIX named access ACL (ext4), *not* a broad shared group:
owner writer UID:GID, user::rwx / rw-, user:<reader>:r-x / r--,
group::---, mask::r-x / r--, other::---. Exact resulting modes 0750
directories and 0640 files; mask bits are not an owning-group grant.
No default/inherited ACL, additional named entries, links, special
files or other owner/device. Verify actual binary ACL xattr on each
opened inode (including root, stable lock, tree and every file read);
unexpected ACL/mode fails closed even when a structural PNG proof is
cached. Missing ACL support fails closed; no chmod-only degradation.
Write and mkdir start private 0600/0700, verify exact owner/gid and
absence of ACL, then grant precisely the named read-only ACL and fsync.
No default ACL on parents. Journal, staging, receipt, .next metadata,
rename and recovery all follow this policy. No changes to v1/v2
manifest schema, digest, expiry, transaction ordering, storage cap,
cache proof key or PNG validation. Legacy synthetic callers without
an explicit access policy retain prior 0700/0600 semantics. Dedicated
production entrypoints must opt in to the pinned policy; old installed
audit is not silently updated.

The reader UID is a trusted service identity for raw reads: DAC
protects integrity, not expiry/confidentiality against arbitrary code
running as reader. It can read all stored evidence, including metadata
and expired or staged files, if compromised; HTTP still fail-closed
under the same stable flock, ledger and TTL. Operator must never
receive this UID, a shell, or direct filesystem access (#593).
Reader may acquire the stable O_RDONLY exclusive flock and therefore
could deny service; do not treat DAC as availability against a
compromised reader. Root and trusted writer remain trust boundaries.
No claim of revocation of already-open file descriptors or resistance
to arbitrary root/privileged processes. Do not change global ptrace
or grant capabilities. Distinct UID prevents ordinary cross-UID
process-memory/namespace access; real service configuration and absence
of privileged capabilities still require acceptance.

## Migration and rollback (separate approval required)

tools/visual_preview_access_migration.transition is a library, not a
production CLI. It operates only on the already qualified synthetic
inventory and exact caller-supplied Access policy. Hold stable lock,
validate complete legacy/split inventory, no unresolved transaction,
capture or writer/reader peer; open bounded same-device inodes by
dirfd, check exact owner/mode/ACL before changing any, preserve bytes,
owner and inode, including lock. Grant root ACL last, revoke root ACL
first. Every ACL change fsyncs inode; revalidate entire inventory under
target policy before release of lock. Revocation first removes
effective group-class permissions then removes ACL (removing xattr
alone can retain its mask as mode bits). Caught exceptions attempt
reverse-order restoration of only touched verified inodes; no
automatic crash repair, no deletion/reinitialization and no expiry
refresh. Mixed ACL after interruption rejects inventory; if restore
itself fails, stop and retain evidence. No claim of atomic multi-inode
migration. Never rely on root ACL revocation to close already-open FDs.

Before actual migration, after separate agreement:
1. Qualify exact main/release hashes, current dedicated mount UUID,
   fsid/backing inode/device, host/volume reserve, stable lock and
   complete dry-run. Stop and prevent activation of reader/socket,
   audit/timer and all writers of this store only. Verify no open
   handles/processes of either identity and no other maintenance job.
2. Provision distinct static reader UID/GID only after collision,
   group, NSS and local DAC review. Record exact UID/GID; no access
   to SSH operator group. Root-owned durable preflight evidence:
   full bounded list of relative paths, types, dev/inode, UID/GID,
   mode, ACL xattrs including absence of default/access ACL,
   size and SHA256 all regular files (empty lock included), mount
   pins, installed units/current and prior config. Preserve evidence
   outside store, root-only, fsync and independent SHA256. Reject
   unknown paths, inherited ACL, or an incomplete inventory. Ensure
   the target policy is identical to verified identity.
3. Stage root-owned code and pin without activation. Run transition
   as writer using verified dedicated-volume policy and explicit
   Access pin; no generic recursive chmod/chown/setfacl. Check
   bytes/inodes/owners unchanged and exact ACL, mount identity and
   full synthetic dry-run under new code. Keep root-owned rollback
   inventory, old release and unit copies. No store init, format,
   restore of stale ledger or modification of backing. If pin or
   release is not exact, stop.
4. Separate isolated real service acceptance: actual two roles,
   no supplementary groups, DAC read/write denials even outside
   sandbox (only synthetic fixtures), read-only sandbox and cgroup,
   same lock contention, no auto-mount/fallback, peer process
   isolation, response integrity and benchmark. Do not expose SSH
   or enable reader/audit timer yet; #593/#594 still gates.
5. Rollback: stop reader/socket and all store actors, close all open
   handles, revoke root access first and run reverse transition
   under same lock. Verify exact prior metadata/ACL/byte hashes and
   mount pins, restore prior root-owned release/current and own
   unit/config only. If crash caused mixed policy, do not invoke
   ordinary transition on unknown state or reinitialize: use saved
   root-owned inventory to classify every inode as exact old,
   exact new or known zero-mask intermediate; no other state
   accepted. With actors stopped and lock held, recover only
   verified exact inode metadata to prior policy, root first for
   revoke, fsync and verify all prior hashes and legacy dry-run.
   Any mismatched inode, bytes, foreign ACL or missing evidence
   is NO-GO for automatic repair. Do not restore bytes from
   outdated snapshots, alter other services/accounts or start timer.
   Keep reader access disabled until separate acceptance.

## Evidence and limits

Tests: real ACL xattrs in Linux scratch, migration round trip and
stable lock inode, injection failures during migration and revoke,
split init/commit/recovery, wrong UID/mode/default ACL, warm-cache
ACL tamper and response opened-FD check. Source tests use explicit
numeric fixture IDs. Opt-in tests/benchmarks/visual_preview_access_probe.py
uses only disposable numeric UIDs in a verified 6p4d4 scratch on
/data, no passwd/group entries; caller drops all capabilities/groups,
runs test writer then reader and outsider; writer peer PID must be
verified, only synthetic peer metadata inspected. No actual writer
or store accessed. Benchmark --split uses existing #591 harness
with synthetic identities and explicit migration; test unit uses
setpriv to drop capabilities before Python, no production activation.
Two cold/warm pairs (one per endpoint) at 256MiB/25% CPU/32 tasks:
HTML 16.309/7.488 s, PNG 15.800/6.905 s, 4/4 complete HTTP 200 <=20s,
PNG pinned SHA256, 120 distinct images. Highest memory.peak 207056896
B (~197.5 MiB), no OOM. Higher observed cgroup peak than #591, includes
page cache; no claim exact peak equivalence. Full repeat benchmark
after #593/#594 in 6P.4D.7, cold proof cache not host page cache.
Systemd numeric User= test failed 217/USER (no account); used
bounded transient harness with setpriv, no useradd/groupadd.
All temporary files on /data with 11GiB/350000 inode reserves.
Remaining gates: actual account/pin/ACL migration, service sandbox,
restricted transport #593, durable time #594, combined acceptance.
