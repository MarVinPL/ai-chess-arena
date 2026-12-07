# Native STOP receipt-gated drain (#458)

The Android outbox accepts only a validated coordinator receipt for the exact
canonical STOP2 report. A receipt is not a dispatch/install authorization or
checkpoint ACK. HTTP delivery is outside this change (#459).

Under the shared Rust journal gate, compare the current report, persist
`stop-delete.stage` (0600), fsync, rename to `stop-delete.intent`, fsync the
private directory and read back the intent before invoking the dedicated
CredentialVault/JNI/Kotlin CAS. The marker contains three SHA-256 hex digests
(report, receipt binding including nonce, integrity checksum), not the raw
lease or STOP payload. Kotlin checks the marker, expected plaintext and slot
before synchronous SharedPreferences removal and absence readback. Generic
journalDelete still rejects NativeStop. Rust reads back the slot before
publishing state E. The tombstone remains until a different joined STOP2 is
published. Old receipts cannot delete a different current report.

Recovery: a fully written staged intent with matching ciphertext requires a
fresh validated receipt before deletion. A committed intent with matching
ciphertext permits retry with a fresh receipt for the same report. A committed
intent and confirmed absent ciphertext permit completion of E, including a
valid interrupted E-stage rename. Missing, malformed or conflicting evidence
blocks; partial staging is deliberately fail-closed. A checksum detects
accidental corruption, not malicious modification by an actor with app-private
storage access. No secrets are logged.

Validation: host Rust tests cover synthetic vault state, process exit before
and after deletion, committed drain, stale receipt rejection and concurrent
gate use. Android compilation and real-device Keystore/SharedPreferences
durability are separate checks. No transport, install, ACK or resume changes.
