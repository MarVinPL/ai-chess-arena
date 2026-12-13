# Visual Preview — fixed-destination SSH transport (#593 / 6P.4D.5)

Source only, no live installation or account provisioning. Supersedes
the arbitrary StreamLocalForwarding proposal from 6P.4A/B. Existing
OpenSSH server; no second daemon, Caddy route, OAuth or VPS TCP
listener. #594 persistent time and real combined acceptance remain
gates.

## Three identities and fixed route

Writer owns the store; reader has the exact named read-only ACL from
#592; operator arena-preview-operator has neither storage UID/group
nor store ACL. The operator is a distinct static account/group, no
supplementary groups, sudo, credentials for other services or writable
home. Existing root-owned reader.json pins its exact UID/GID; source
relay reuses that check in the explicit relay role and checks real and
effective UID/GID, account/groups and separation from both storage
roles. Reader still independently requires SO_PEERCRED exact operator
UID before reading an HTTP request.

Source files:
- deploy/visual-preview/ssh/operator.conf — Match User template, not
  an active sshd fragment.
- deploy/visual-preview/ssh/arena-preview-login — dedicated restricted
  login executable, not a general shell.
- tools/visual_preview_relay.py — fixed AF_UNIX connection and bounded
  single request/response transfer, no bind or subprocess.
- tools/visual_preview_client.py — local Python/OpenSSH adapter.
- existing tmpfiles template adds relay.lock, not a new service.

Planned shell path /usr/local/libexec/arena-preview-login root:root
0755, all ancestors root-owned and non-writable by untrusted users.
Use as the operator's login shell instead of a general shell.
OpenSSH ForceCommand invokes the login shell with -c; the executable
accepts precisely "-c arena-preview-relay-v1", original requested
command exactly "arena-preview-relay-v1", no extra arguments,
non-root real/effective UID and non-TTY stdio. Other commands,
interactive login, subsystem, SFTP and missing original command
refused before importing the relay. The isolated Python interpreter
ignores user Python environment, clears environment and loads only
the root-controlled current release after validating the release
path and root-owned flat module files; no user-controlled module
path, command evaluation or shell expansion. The root trust boundary
includes the interpreter, system packages, installed release files,
PAM and sshd. No claim of safety if root or the operator account is
already compromised outside this restricted login route.

Effective Match User: publickey only, no password/keyboard-interactive,
exact root-managed AuthorizedKeysFile, no alternate key lookup or
trusted CA/principals, ForceCommand fixed token, DisableForwarding yes
plus explicit denial of TCP/StreamLocal/agent/X11/tunnel, no TTY,
user rc, MaxSessions 1. Do not use MaxSessions 0 (blocks relay too).
PermitUserEnvironment is global-only on installed OpenSSH 10.0p2:
do not put it inside Match or change other users' configuration.
Require its effective value no and AcceptEnv restricted to existing
LANG/LC_*/COLORTERM/NO_COLOR (no loader, Python, PATH, shell-startup
or SSH_ORIGINAL_COMMAND environment injection). Inspect PAM and
/etc/ssh/sshrc; no user-writable startup path or injected dangerous
environment before the interpreter starts. Dedicated home root-owned,
non-writable; no authorized keys in home. Do not add a general shell
or automatically register the restricted shell in /etc/shells; if
PAM/account policy prevents safe login, stop for separate review.
One key entry per explicitly approved public key, restrict option
and command="arena-preview-relay-v1", no environment/CA/other grants.
No private key on server. Validate real key-only login and revocation
in a separate approved step.

Relay requires complete bounded HTTP/1.1 request and EOF on stdin
within 3s; reuses strict reader parser, only GET/HEAD, canonical
gallery paths /, /index.html or valid UUID series path and
PNG/manifest/SHA256SUMS suffix. No arbitrary path/host/port or
proxy header, no request body, pipelining, percent traversal, query,
Range, upgrade or cross-origin. Reconstructs canonical request,
connects only to /run/arena-visual-preview-reader/gallery.sock,
checks the kernel SO_PEERCRED on client side for systemd PID1/root
(1,0,0), never trusts a peer's self-reported identity. This is the
listening socket created by systemd, not the reader process UID;
actual credential behavior at activation must be qualified. If it
differs, NO-GO, no bypass. Reader independently checks operator UID.
No direct access to other UDS or filesystem via relay.

Root-owned parent /run/arena-visual-preview-reader root:operator
0751, socket root:operator 0660 as before; relay.lock root:operator
0640, empty single-link regular inode, exact parent and inode checks,
O_RDONLY nonblocking exclusive flock. One admitted relay across
connections; contention fails closed. Never create lock in relay or
replace it while sessions are active. MaxSessions 1 is per SSH
connection; flock does not bound pre-auth SSH process count or stop
a valid key holder from causing denial of service. Existing sshd
rate policies and per-operator connection/resource limits require
separate operational review, no global changes here. Session max
40s total, bounded request 8 KiB, output max 8 MiB + 8 KiB,
64 KiB streaming reads, deadline-bound nonblocking stdout writes.
No persistent file/cache or response replay; closes on error,
deadline or disconnect. A partially transmitted response cannot be
retracted. The reader retains its own 30s request deadline, TTL and
SHA256 checks, no new clock policy in relay. SSH/OS buffers may
delay bytes already transmitted; #594 and combined acceptance must
account for this, no claim of revoking previously delivered bytes.

## Local client (source; not installed)

Run from a verified checkout on the operator's trusted device with
Python 3 and OpenSSH. CLI takes only explicit host (DNS or IPv4),
port, absolute identity and verified known_hosts file paths; optional
absolute --ssh-binary for nonstandard local installs such as Termux.
Paths limited to safe characters, no spaces, no arbitrary SSH
arguments. IPv6 literal hosts not implemented. Host key must be
verified through a trusted administrative channel before access;
never auto-accept unknown key or disable verification. Uses -F
/dev/null, StrictHostKeyChecking=yes, explicit known_hosts,
IdentitiesOnly, no automatic agent, BatchMode, no password fallback,
no SSH forwarding/control multiplexing/proxy/local command. Current
client requires the selected key to be usable noninteractively;
encrypted key requiring a prompt is not supported by this version.
Do not weaken the key protection to work around that; plan explicit
local agent support separately if needed.

Example only, after approved server acceptance:
python3 -m tools.visual_preview_client --host HOST --identity /absolute/path/to/key --known-hosts /absolute/path/to/verified_known_hosts
Open http://127.0.0.1:18790 in a browser on the same device. Client
binds only IPv4 loopback, fixed port/backlog 4, serial requests,
one SSH exec and EOF per HTTP request. No -L, -R, -D, public listener,
forwarding or remote command from browser. It validates Host/Origin/
Sec-Fetch-Site and strict request before starting SSH, reconstructs
one canonical request, validates exact reader status/headers/CSP/
no-store and bounded body length, streams response without durable
copies; no extra bytes forwarded. Closes incomplete/error response,
does not append a second response. Deadline 45s including SSH and
transfer; kills/reaps its own SSH process on interruption. Repeated
requests establish separate SSH connections; actual end-to-end
latency, browser concurrency and Android/Termux compatibility are
not yet measured. Loopback is a trust boundary of the local device,
not protection against other local processes; do not share port
or expose it outside the device. Stop client when not in use.

## Installation acceptance and rollback (separate approval)

Before any change:
- Review current main, protected source hashes, #592 actual migration
  and distinct reader/writer/operator IDs; confirm #594 qualification
  and combined acceptance gates before exposing access. Existing
  services remain unchanged. Preserve root-owned evidence and exact
  original sshd config/Include/Match graph, account/group/NSS and
  public-key inventory, known-good independent admin channel.
- Qualify dedicated shell path, root-owned release/current and code,
  root-owned empty home, reader/operator pin, socket/lock metadata,
  no other access granted to operator. Check NSS duplicates/groups,
  PAM/account lock behavior (no password auth), safe startup env
  and all other relevant access paths. Stage only owned files;
  approved public key only. Do not register an account or modify
  actual SSH before separate authorization.
- Check staged complete config with sshd -t and sshd -T -C for actual
  operator and existing accounts, addresses/Match rules. Require all
  effective restrictions above; compare existing identities to saved
  baseline. The composed-file check here covers two users from
  localhost, not every possible real address or policy. If Include
  order, PAM, existing Match or environment conflicts, stop; no
  blanket rewrite or weakening. Only separately approved reload
  while independent admin channel remains usable.
- Real acceptance on synthetic store: authorized fixed command
  and EOF produce reader request/peer UID; unauthorized key,
  arbitrary exec, shell/PTY/SFTP, local/remote/dynamic TCP and
  StreamLocal forwarding, agent/X11/tunnel and extra groups denied.
  Verify actual socket peer credentials, lock contention/release,
  root-owned files, no access to other UDS (controlled fixtures,
  no probes to unrelated production services), no raw store/SSH
  identities, no global service changes. Test client from owner's
  actual device, host-key mismatch, timeout, disconnection, SHA256
  of returned PNG, TTL and revocation. No actual capture until
  separately accepted. No guarantee that removing key closes
  existing sessions; revoke and close verified operator-specific
  sessions and client processes.
- Rollback: stop operator client and verified operator-only sessions;
  stop only reader socket/service if separately activated, prevent
  new activation. Remove/revoke only approved operator key and
  own staged Match fragment after validating exact hashes, restore
  previous account configuration and own shell/release/pins/lock
  files as documented; no store deletion/format or ACL downgrade
  without #592 rollback. Validate restored config with sshd -t and
  -T -C, separately approved reload and independent admin login
  proof. If changes to existing configs or sessions are detected,
  halt and use preserved evidence. Do not restart sshd/VPS,
  change Caddy or enable timer.

## Source evidence

OpenSSH 10.0p2 installed parser: isolated and composed scratch
sshd -t / sshd -T -C, effective operator restrictions PASS,
before/after debian and caddy localhost configs byte-identical.
PermitUserEnvironment inside Match initially rejected and corrected
without global changes. Actual ssh -G confirms client options,
no authentication or connection to a remote host. Linux socketpair
and pipe streaming, real kernel peer credentials on synthetic
socketpair, mock systemd peer credential acceptance/denials, actual
root-owned synthetic lock flock contention/release, strict framing,
login gate refusals, group/UID mismatch, client fake SSH process,
response limits and partial transfer. No actual systemd socket,
sshd session/account, key, listener or real store used in test.
No heavy PNG benchmark repeated; #591/#592 source and evidence
preserved, combined transport/clock benchmark remains required.

## Separation from closed ingestion (#603)

A historical-import grant never authorizes reader startup or successful
responses. Closed import does not require opening SSH, unlocking
accounts or starting any listener. Actual restricted SSH/PAM/peer/relay
and negative transport acceptance remain mandatory before a separate
private-serving grant; positive GET/HEAD acceptance follows that grant.
No change to the SSH configuration or transport requirements.
