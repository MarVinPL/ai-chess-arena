# Visual Preview — durable time qualification (#594 / 6P.4D.6)

Source only. No installed state, clock changes, new account, service,
timer, automatic renewal, deployment or actual capture. Existing
reader/writer ACL and restricted operator SSH contract are unchanged.
The source reader refuses dedicated-volume access without a qualified
lease; legacy purely synthetic callers retain their fixture clock.

## Trust and bounds

NTP synchronization alone is not proof of correct UTC. A trusted root
maintenance issuer must independently qualify the time source and
attest a conservative absolute UTC uncertainty, including acquisition
and sampling error, of 100–2000 ms. No supplied absolute wall value
from a client, browser, writer, or operator is accepted. At issuance
require timedatectl NTPSynchronized=yes and read-only kernel TIME_OK.
At every reader time observation require TIME_OK again, and the current
kernel maxerror plus the 100 ms sample bracket must be within the
attested error. Pending leap seconds, kernel query failure or
unsupported ABI are fail-closed. Linux glibc LP64 x86_64/aarch64
ntp_gettime is a read-only query, not a clock setting operation;
actual host x86_64 query verified. Other ABIs must be qualified
before support, not silently use wall time. No CAP_SYS_TIME granted.
The kernel status may lag the actual loss of an external source;
no claim of continuous external validation between observations.

A lease is at most 300 s of CLOCK_BOOTTIME (includes suspend). Sample
boot_id, tick and UTC wall nanoseconds, bracket <=100 ms. Trust a
conservative elapsed UTC rate interval [0.99,1.01] times boottime
elapsed over this short lease; this is an explicit platform/time
source assumption, not a proof against a broken hypervisor/clock or
malicious root. For delta from the initial tick:

    low  = wall - error + floor(delta * 99/100)
    high = wall + error + ceil(delta * 101/100)
    ceiling = wall + error + ceil(duration * 101/100)

Use integer arithmetic and round lower down/upper up to datetime
microseconds. The current wall sample is a consistency check against
the interval with the attested uncertainty on either side; it never
determines the effective TTL time. Small tolerated wall rollback
cannot make the upper bound decrease; larger steps are refused.
Reader uses lower UTC for existing manifest creation/ledger admission
checks, upper UTC for TTL and rendering. Expiry is strict (now < expiry).
This may expire series early or temporarily block a newly committed
ledger until the lower bound reaches its timestamp. No data or TTL
rewrites. State is re-opened and validated on every observation,
including before response and each send chunk (even empty HTML).
No cached clock qualification, no fallback to current wall time.
In-process high-water check is preserved as defense in depth.

## Durable state and publication

Planned fixed directory /etc/arena-visual-preview/time, root:root 0755,
root-owned non-writable ancestors, no symlinks. state.json root:root
0644, one regular inode, exact mode and no access/default ACL, bounded
strict JSON. issuer.lock root:root 0600, empty single-link regular file,
stable exclusive flock; no replacement while issuer active. This is
separate from the store lock, and neither reader nor writer writes
the time state. The state is persistent outside the loop volume.
Opened descriptors, exact metadata, bounded reads, matching inode
and double snapshot around clock sample, no .next leftovers.
No secrets, no network listener, no new long-running process.

Exact schema 2: generation, status, boot, tick, wall, error, duration,
ceiling, purpose. Integer UTC/tick/duration/error nanoseconds, generation
strictly increasing, boot ID canonical UUID string. States:
- seed: generation 0, boot empty, tick/wall/error/duration 0, positive
  independently qualified floor (ceiling), purpose null. Not a grant.
- pending: full next reservation. Not a grant.
- active: same full reservation, only valid in its boot and time bounds.
- revoked: same ceiling, purpose and generation, not a grant.

Pending, active and revoked reservations carry exactly one purpose:
historical-import or private-serving. No default, wildcard, or audit
grant. A schema 1 state, missing/unknown purpose or mixed state fails
closed for reads and issuer operations; never automatically convert,
reset or recreate it. If an earlier reservation exists, separate
reviewed migration must preserve its independently evidenced maximum
ceiling and generation. There is only one state, lock and sequence.
A change of purpose is a new nonoverlapping reservation, not an edit
to an active or revoked grant.

The root maintenance command tools.visual_preview_clock_issue requires
explicit --purpose (historical-import or private-serving), --seconds
(1–300) and --uncertainty-ms (100–2000). Use only
from a verified root-owned release and with independent time-source
evidence. Neither invocation nor NTP status alone establishes trust.
No automatic seed, recovery, renewal, CLI path override or lease
issuance from the reader. Explicit --revoke preserves the ceiling
without requiring NTP; no implicit renewal on reboot.

Under root-only stable flock, validate current complete state and
reserve new ceiling before access. Require the new lower wall bound
>= previous reserved ceiling, even for renewal in the same boot.
For same boot also require previous monotonic lease ended. New boot
invalidates old active lease; restarting reader does not reset
the old lease's anchor or ceiling. No overlapping leases. This is a
deliberate availability trade-off: with a 300s lease and uncertainty
up to 2s, several seconds of renewal gap are expected; after reboot
or clock rollback, gap may be substantially longer. Manual renewal
is not continuous service. Automation, if desired, needs a separate
decision and acceptance; do not activate any timer in this task.

Publish:
1. Write exclusive state.json.next with pending reservation, fsync
   the file after exact metadata validation, atomic rename, fsync
   parent directory. Only after that succeeds is the reservation
   durable enough to permit an active grant.
2. Re-sample and qualify the clock. Write active state with exactly
   the same purpose, generation and ceiling using the same fsync/rename/fsync
   sequence. If active rename is visible but its final directory
   fsync fails, the prior pending fence is already durable: a
   power-loss fallback to pending denies service, not an earlier
   grant. An issuance reported as failed must be checked before
   attempting any further publication. Do not retry blindly.
3. On interrupted pending, missing/corrupt state or leftover .next,
   refuse reads and new automatic issuance. Retain all evidence.
   If a pending write itself fails before durable rename, the prior
   state is either seed or an already ended/non-overlapping grant.
   Revocation returns success only after durable replacement.

The guarantee assumes trusted root/issuer, persistent filesystem
durability, valid boot identity and the stated time/rate bounds.
It does not cover rollback of the entire disk/root-owned state by
root, compromised time authorities, or deliberate boot/monotonic
clock forgery. Loss of state is never a reason to recreate seed.
Restoring an old backup of state to re-enable access is forbidden.

## Reader transmission and transport

All successful responses, including HEAD/empty gallery, require a
valid current private-serving lease. Historical-import refuses startup
and all successful responses, even for an empty inventory. Each response
and chunk remains bound to the exact original reservation identity.
A replacement grant cannot continue an in-flight response. Bound each send by existing 30s request and
5s send deadlines, absolute boottime lease expiry and conservative
series expiry (convert upper-bound time to tick deadline using
rate 101/100, subtract elapsed ticks since the sample). Re-read
lease and check clock for each <=64 KiB chunk; no new successful
chunk after observed loss, revocation or expiry. No raw-data
replay or persistent cache; existing hash/receipt/ACL checks and
resource caps 256 MiB/25% CPU/32 tasks unchanged. No storage lock
during socket I/O. 503 when qualification fails before response;
close if already transmitting. 404 for an expired series under a
valid lease. Bytes already handed to kernel/SSH/browser buffers
cannot be recalled. The relay/local client retain their existing
bounded transfer deadlines; no claim that a slow or suspended
client cannot receive bytes already admitted by the reader after
expiry. Actual end-to-end buffering and suspend/deadline behavior
are required combined acceptance, not covered by unit tests.

## First use and recovery/rollback (separate approval required)

Do not run commands in the live state path during source review.
Before initial provisioning, verify exact release/main, actual account,
split ACL and mount gates, and prove no previous qualified grant of
either purpose. Record root-only evidence of prior time state (absent
on proven first use), ledger observed_at and any prior served/observed
time or reservation evidence, clock source and absolute uncertainty;
validate UTC floor >= all prior served/observed times and reservations.
Only for proven first use create the root-owned directory, stable lock
and neutral schema 2 seed with this explicitly qualified ceiling;
exclusive creation and file/directory fsync, independently record
hashes/metadata. Absence of files alone is insufficient. Initial seed
is not a grant and requires the same renewal floor.

Closed historical ingestion may be separately approved before actual
SSH activation. Require reader and operator password locked and expired,
no operator key or new SSH activation, no runtime socket/relay.lock,
no scoped sessions, processes, open store handles or pending jobs,
reader/socket/timer inactive with no activation links, actual mount and
split ACL acceptance. Recheck before seed, grant, handoff and completion;
unexpected activation means stop and revoke the valid grant if possible,
preserving evidence. Only historical-import may qualify preparation,
commit and explicit recovery. Its handoff is tied to boot, generation,
purpose and deadline (<=60s). After verified import, revoke without
reducing the ceiling. The operation must finish before the original TTL.

Private serving remains separately approved: qualify actual operator-only
SSH restrictions (including CA isolation), PAM, distinct accounts,
peer credentials, relay, PID1 socket, sandbox, independent administrative
access and negative transport tests before granting private-serving.
No positive qualified HTTP is required before that grant; positive
GET/HEAD acceptance follows it within an approved bounded test.
A prior import grant, even revoked, must satisfy the same durable floor
and same-boot monotonic deadline before a serving reservation. No
account activation or SSH changes are authorized by the time issuer.
Historical audit can read either valid scope, checking one unchanged
reservation across the operation; it never serves, admits or deletes.
No lease permits wall-clock fallback.

If time source loses qualification, refuse access; trusted
administrator can revoke lease, stop verified operator sessions
and prevent new activations. Before recovery collect root-owned
immutable evidence of state.json, .next (if present), prior
issuance receipts, exact generation/ceilings, filesystem and
clock source. A valid pending or .next reservation is a possible
durable fence; preserve the maximum independently evidenced
ceiling and generation, never use a lower floor. If exact
state or maximum previously granted ceiling cannot be proven,
NO-GO; no automatic recovery or seed. Recovery of a proven
interrupted reservation is a separate authorized manual root
procedure to install a revoked (non-grant) state preserving the
maximum ceiling/generation and associated purpose, with exact metadata/atomic fsync
protocol. Do not restore an old active grant, reset generation,
remove unknown files, change system time or alter ledger/expiry.
Qualification and lower-floor reach must be demonstrated anew.

Rollback of code/config must not roll back time state. Stop
reader/socket/operator sessions and keep reader disabled; preserve
the highest root-owned ceiling and evidence. Older reader without
lease enforcement must not be used to serve data. Restore only
approved release/unit files as needed, never downgrade TTL or
re-enable old access automatically. Retention and capture remain
separately gated. Full operational acceptance: real sandbox
ntp_gettime availability, durable fsync/boot behavior (no reboot
without separate approval), missing/mixed state refusal, real
revocation, all three identities, transport and full combined
cold/warm benchmark. No requirement to grant new privileges to
make the read-only time query work.

## Test evidence

Synthetic clock/boot/UTC uncertainty and real file operations:
restart/rollback without resurrection, reboot/non-overlap and
durable floor, invalid states, detected NTP failure/leap, delayed
sample, missing/corrupt state, symlink, .next, missing lock,
nonroot issuer denial, revocation, snapshot change, injected
publication/fsync interruption, TTL and lease expiry during
send, absolute budget and lower-bound future-ledger rejection.
Real root-owned disposable fixture on /data exercises publication
and fsync, non-root DAC read-only and refusal of writes, wrong
mode and revocation. No actual lease created or clock modified
in /etc. Actual kernel time queried read-only outside service
sandbox; simulated reboot does not prove a real VPS reboot.
No new resource limits or heavy benchmark in this stage.
