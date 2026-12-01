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
boundary. Full model loading and inference with the pinned llama.cpp remain
for the executor integration. The probe has no Arena transport, signing
identity or ACK path.

Build with a Linux x86-64 host, JDK 21, Android SDK Platform 36, Build Tools
36.0.0, NDK 27.2.12479018 and `zip`. The build runs the host-side observation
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
