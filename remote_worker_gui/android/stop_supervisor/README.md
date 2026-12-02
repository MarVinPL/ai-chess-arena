# Independent Android STOP supervisor

Issue #291. The Worker and supervisor are separate APKs, UIDs and signing
identities. The supervisor provisions its own observer key in Android Keystore;
the coordinator must independently pin its public key. Neither the Worker
nor the isolated executor receives that private key. Both Binder peers verify
the actual installed package, current signing certificate and UID. Debuggable
peers and missing or invalid pins are rejected.

## Build and configuration

Run the existing standard Android CI compile check locally with the installed
SDK/NDK: `bash tests/android/stop-supervisor-prototype/build.sh --check-supervisor`.
This compiles Java, DEX, manifest and ARM64 JNI syntax with a deliberately
unusable fixture and no signing. The supervisor and instrumentation share
the same execution and observation source to avoid divergent protocol code.

For an unsigned ARM64 companion, set public configuration
`ARENA_SUPERVISOR_ORIGIN` (canonical HTTPS origin without port/path),
`ARENA_SUPERVISOR_WORKER_ID`, and `ARENA_SUPERVISOR_WORKER_CERT_SHA256`
(the exact current Worker signing certificate digest). Set `LLAMA_SOURCE_DIR`
to a clean checkout of the same upstream pin as the Worker; run
`bash tests/android/stop-supervisor-prototype/build.sh --supervisor OUTPUT.apk`.
Signing, observer public-key enrollment and release are separate approved
operations. Build the Worker with the exact public companion certificate
digest in `ARENA_STOP_SUPERVISOR_CERT_SHA256`. No default production trust
pin or signing key is supplied. Both native dispatch gates remain false.

## Handoff and recovery

The native Worker holds the local-operation, credential and verified GGUF
session permits until the descriptor is accepted by the authenticated
companion. Before the coordinator offer, a private, fsynced journal binds
the origin, Worker, job, lease digest, workload and model admission hashes.
No bearer secret or filesystem path crosses Binder. The isolated executor
revalidates model bytes and the trusted assignment. A retry of an unregistered
handoff requires the identical workload and admission; a registered lease
cannot receive a replacement execution. A STOP between offer and registration
can use a separately signed empty Binder claim; this path never loads a model.

The companion persists signed terminal evidence before submitting it. After
restart it may replay that exact evidence. If STOP wins before a signed
`completed` observation reaches Arena, Arena records it as STOP-only
evidence for the exact pending request and canonical checkpoint, never as
an inference result. The typed `stop_proof_recorded` receipt is durable
and idempotent, including after finalization. It is not STOP ACK: the
separate STOP2 Worker receipt is still mandatory. A STOP-only proof cannot
release the local handoff fence before ACK. The Worker clears its fence only
after an authenticated nonce-bound coordinator response confirms independently
verified death of its exact lease. STOP still requires the separate durable
Worker receipt and the coordinator checkpoint transaction. Expiry, missing
assignment, lost IPC, or absent/corrupt proof cannot manufacture death or ACK.
If the observer dies before durable proof is written, recovery deliberately
remains fenced pending trusted reconciliation. An offer lost before the
coordinator commits it, concurrent with STOP, likewise remains fenced.
Physical validation of Binder death, real GGUF, restart and independently
signed package provisioning remains in final device acceptance (#473).
