# Android STOP supervisor probe (#291)

This standalone debug APK uses a package separate from the Worker. It exercises
a supervisor that launches a new, non-exported isolated service for each
execution. The supervisor uses a fresh instance name for each bind, registers a
death recipient on the Binder returned for that bind, and checks for death of
that same Binder after submitting STOP. The service exits its own process.
Service disconnection alone supplies no evidence. Lost bindings, unexpected
exits before STOP, and replacement Binders fail closed. A new supervisor starts
with an empty in-memory observation and creates a fresh instance.

The isolated process receives a read-only descriptor of a private fixture via
Binder. It checks SHA-256 against the expected digest and uses JNI to verify and
map the GGUF magic bytes through that descriptor. The mapping remains owned
by the service process until exit. The fixture stays immutable during the
probe. This checks descriptor access and native mmap through the isolation
boundary. The optional real-model case below exercises native decode in the
same isolation model. The signed transport is available in the separate sandbox
instrumentation case below.

Build with a Linux x86-64 host, JDK 21, Android SDK Platform 36, Build Tools
36.0.0, qualified NDK 30.0.16248370, CMake 4.5.1, Ninja 1.13.2 and `zip`. The build runs the host-side observation
regressions and signs the output with a disposable debug certificate.

```sh
./build.sh /tmp/stop-supervisor-probe.apk
```

At the physical Android acceptance stage in #473, use an ARM64 Android 12+
device. The instrumentation uses a synthetic fixture and checks private
descriptor access, digest and read-only enforcement, two independent isolated
instances, unexpected exit, disconnection and a fresh supervisor with a lost
binding.

```sh
adb install /tmp/stop-supervisor-probe.apk
adb shell am instrument -w pl.arena.stopprobe/.StopProbeTest
adb uninstall pl.arena.stopprobe
```

The expected result includes
`PASS: isolated GGUF descriptor and STOP supervisor`.

## Real llama.cpp executor

Set `LLAMA_SOURCE_DIR` to an absolute path for a clean checkout of the exact
llama.cpp revision in `remote_worker_gui/android/build_embedded_llama.sh`.
With CMake and Ninja installed, the same build command packages a CPU-only
llama.cpp build and the JNI executor. The isolated executor calls the Worker’s shared `arena_llama_bridge.cpp`
through its read-only descriptor ABI `arena_llama_model_open_fd`. Both
path-based and descriptor-based opens use one model lifecycle, and the probe
uses the same measured greedy generation loop as the Worker. Only the standalone
case repeats a synthetic chess prompt. The descriptor is duplicated and retained
until model cleanup. This remains an instrumentation adapter, not production assignment routing. The optional
instrumentation case waits for a successful decode, sends STOP, and checks
for death of the exact executor Binder.

Install the APK before copying a small, single-file GGUF. Use the SHA-256
from the trusted model source and leave the file unchanged while it is in use.

```sh
adb install /tmp/stop-supervisor-probe.apk
adb shell -T "run-as pl.arena.stopprobe sh -c 'mkdir -p files && cat > files/probe-model.gguf'" < /path/to/probe-model.gguf
adb shell am instrument -w -e model_sha256 "$EXPECTED_GGUF_SHA256" pl.arena.stopprobe/.StopProbeTest
adb uninstall pl.arena.stopprobe
```

The real-model case also prints `PASS: isolated llama.cpp decode and STOP`.

## Signed STOP in an Arena sandbox

The debug APK and its key are for an isolated test coordinator. Use the same
installed APK for public-key export and the run.

```sh
adb shell am instrument -w -e observer_provision 1 pl.arena.stopprobe/.StopProbeTest
```

Pin the exported DER hex as bytes using
`WorkerUpdatePause(sandbox_db).pin_native_stop_observer(worker_id, public_der)`.
Enable `ARENA_ANDROID_STOP_OBSERVER_API_ENABLED=1` on that coordinator and
expose it behind HTTPS with a certificate trusted by Android. Use an active
Arena-bound v4 assignment with the expected model. The Worker harness offers
that exact lease through `native-stop-handoff` using its machine identity.
The supervisor fetches the assignment over its signed channel using only the
Worker ID and the supervisor instance ID. It checks the returned model digest
against the expected GGUF and registers before loading it. Arena provides the
validated v4 FEN, sorted legal moves, variant, and token/time budgets from the
same authoritative assignment snapshot. The observer validates the typed
workload, passes it through Binder, and the isolated service reconstructs and
validates it independently. The assignment response alone has an 8 KiB bound;
other observer responses retain their 1 KiB bound. The real assignment is
generated once using the production prompt and token cap. The default STOP
probe does not send its move. Optional instrumentation argument
`observer_result=1` uses the independently signed completion contract: the
native owner closes the model before returning bounded bytes, the isolated
service accepts one legal UCI from the assigned list, and the supervisor
reads it from the exact Binder, requests planned exit and observes that same
Binder's death before sending a signed `completed` observation. The Arena
validates the active v4 lease, registered instance, pinned key, predecessor,
credential and legal UCI in one transaction. The response is receipt only;
the existing Arena checkpoint CAS applies the move. A STOP arriving before
or after the receipt still fences application. If a valid signed completion
has already been committed, Arena binds its durable evidence to the newly
requested STOP and canonical checkpoint in the same transaction. The exact
Worker STOP2 receipt is still mandatory. The proof provenance distinguishes
a request-specific signed termination from a previously signed planned exit;
a corrupt or mismatched completion cannot authorize ACK. If the observer
disappears before sending any valid death evidence, recovery remains blocked.
Production handoff, descriptor lifetime and restart recovery still require
integration of the separate trusted supervisor with the Worker. The isolated
deadline includes hashing/loading; a timeout or unexpected death is not a STOP
acknowledgement. The supervisor claims the exact Binder before registering it
with Arena.
A pending STOP before model open terminates that claimed instance without
starting the model. Assigned OPEN schedules a sole owner and immediately
returns; the observer polls during hashing, model loading and decode, and
EXIT does not acquire the engine or owner lock. A death observed after the
supervisor deadline is rejected. Physical STOP during loading, normal result
delivery and production packaging still require separate acceptance.

```sh
adb shell am instrument -w \
  -e model_sha256 "$EXPECTED_GGUF_SHA256" \
  -e observer_origin "$SANDBOX_HTTPS_ORIGIN" \
  -e observer_worker_id "$WORKER_ID" \
  pl.arena.stopprobe/.StopProbeTest
```

After the sandbox records the start, queue STOP through the Arena coordinator.
The supervisor signs termination only after observing death of its
registered Binder. On HTTP 202 it retries the same signed observation.
The authenticated Worker harness can now read the exact STOP2 identity
through `native-stop-proof-poll` and deliver it using `native-stop-report`.
The native supervised Worker path uses the same endpoints and persists the
report to the existing outbox before delivery. Only the exact verified
termination and receipt together acknowledge the checkpoint.
The expected result includes
`PASS: isolated llama.cpp STOP acknowledged for checkpoint` and the digest.

The signed transport uses the default Android TLS validation, a fixed route,
and no redirects. A fresh instrumentation run creates a fresh instance.
The supervisor receives the job ID and lease digest directly from Arena.
The Worker token and raw lease stay on the Worker side. The Worker build can
offer from its native v4 path behind a closed compile-time gate. The sandbox
harness exercises the route before activating production supervised execution.

Both NDK_HOME and ANDROID_NDK_HOME must select the same qualified NDK. NativeToolchainMigrationV1 requires 16 KiB ELF load alignment and verifies the assembled APK as data; actual runtime qualification is pending.
