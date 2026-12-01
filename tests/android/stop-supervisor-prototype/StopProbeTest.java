package pl.arena.stopprobe;

import android.app.Activity;
import android.app.Instrumentation;
import android.content.ComponentName;
import android.os.Bundle;
import android.os.ParcelFileDescriptor;
import android.os.SystemClock;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.security.MessageDigest;

public final class StopProbeTest extends Instrumentation {
    private String modelSha256;
    private Bundle options;

    @Override
    public void onCreate(Bundle arguments) {
        super.onCreate(arguments);
        options = arguments == null ? new Bundle() : arguments;
        modelSha256 = options.getString("model_sha256");
        start();
    }

    @Override
    public void onStart() {
        Bundle result = new Bundle();
        int status = Activity.RESULT_CANCELED;
        try {
            if ("1".equals(options.getString("observer_provision"))) {
                result.putString("stream", "STOP observer public key (DER hex): "
                    + ObserverTransport.provisionPublicKey() + "\n");
            } else {
                exerciseIsolation();
                check(modelSha256 != null || !options.containsKey("observer_origin"),
                    "Observer transport requires a real GGUF");
                String message = modelSha256 == null ? "" : exerciseRealExecutor();
                result.putString("stream", "PASS: isolated GGUF descriptor and STOP supervisor\n" + message);
            }
            status = Activity.RESULT_OK;
        } catch (Exception | AssertionError e) {
            result.putString("stream", android.util.Log.getStackTraceString(e));
        }
        finish(status, result);
    }

    private void exerciseIsolation() throws Exception {
        byte[] fixture = {'G', 'G', 'U', 'F', 3, 0, 0, 0};
        byte[] sha256 = MessageDigest.getInstance("SHA-256").digest(fixture);
        File file = File.createTempFile("stop-probe", ".gguf", getTargetContext().getCacheDir());
        ComponentName component = new ComponentName(getTargetContext(), ProbeExecutorService.class);
        try {
            try (Supervisor first = new Supervisor(getTargetContext());
                 Supervisor second = new Supervisor(getTargetContext())) {
                launch(first);
                byte[] wrongHeader = fixture.clone();
                wrongHeader[0] = 'B';
                writeFixture(file, wrongHeader);
                byte[] wrongHeaderDigest = MessageDigest.getInstance("SHA-256").digest(wrongHeader);
                check(!open(first, file, wrongHeaderDigest, ParcelFileDescriptor.MODE_READ_ONLY),
                    "matching digest accepted without a GGUF header");
                writeFixture(file, fixture);
                byte[] wrongDigest = sha256.clone();
                wrongDigest[0] ^= 1;
                check(!open(first, file, wrongDigest, ParcelFileDescriptor.MODE_READ_ONLY),
                    "wrong digest accepted");
                check(!open(first, file, sha256, ParcelFileDescriptor.MODE_READ_WRITE),
                    "writable descriptor accepted");
                check(open(first, file, sha256, ParcelFileDescriptor.MODE_READ_ONLY),
                    "isolated process could not read or map the private fixture");
                launch(second);
                check(open(second, file, sha256, ParcelFileDescriptor.MODE_READ_ONLY),
                    "second isolated instance could not open the fixture");

                first.onServiceDisconnected(component);
                check(first.phase() == ExecutionObservation.Phase.READY,
                    "disconnect alone changed termination state");
                check(first.stop(), "could not submit STOP to first executor");
                await(first, ExecutionObservation.Phase.TERMINATED);
                check(second.phase() == ExecutionObservation.Phase.READY,
                    "first executor death affected the second instance");
                check(second.exitWithoutStop(), "could not exercise unexpected exit");
                await(second, ExecutionObservation.Phase.UNAVAILABLE);
            }
            try (Supervisor claimed = new Supervisor(getTargetContext())) {
                launch(claimed);
                check(claimed.claimAssigned(), "isolated claim refused");
                check(!claimed.claimAssigned(), "duplicate claim accepted");
                check(claimed.phase() == ExecutionObservation.Phase.CLAIMED,
                    "claim was not associated with the exact Binder");
                check(claimed.stop(), "STOP before model open was rejected");
                await(claimed, ExecutionObservation.Phase.TERMINATED);
            }
            try (Supervisor restarted = new Supervisor(getTargetContext())) {
                launch(restarted);
                check(open(restarted, file, sha256, ParcelFileDescriptor.MODE_READ_ONLY),
                    "fresh supervisor could not launch an executor");
                restarted.onBindingDied(component);
                check(!restarted.stop() && restarted.phase() == ExecutionObservation.Phase.UNAVAILABLE,
                    "lost binding authorized STOP");
            }
        } finally {
            file.delete();
        }
    }

    private String exerciseRealExecutor() throws Exception {
        check(modelSha256.matches("[a-f0-9]{64}"), "invalid expected model SHA-256");
        byte[] digest = new byte[32];
        for (int i = 0; i < digest.length; i++) {
            digest[i] = (byte) Integer.parseInt(modelSha256.substring(2 * i, 2 * i + 2), 16);
        }
        File model = new File(getTargetContext().getFilesDir(), "probe-model.gguf");
        try (Supervisor supervisor = new Supervisor(getTargetContext());
             ParcelFileDescriptor descriptor = ParcelFileDescriptor.open(model, ParcelFileDescriptor.MODE_READ_ONLY)) {
            launch(supervisor);
            String origin = options.getString("observer_origin");
            ObserverTransport transport = null;
            StopObservation execution = null;
            if (origin != null) {
                transport = new ObserverTransport(origin);
                ObserverTransport.Assignment assignment = awaitAssignment(
                    supervisor, transport, options.getString("observer_worker_id"));
                check(modelSha256.equals(assignment.modelSha256), "Arena assigned a different GGUF");
                execution = assignment.execution;
                long deadline = SystemClock.elapsedRealtime() + assignment.workload.timeoutSeconds * 1000L;
                check(supervisor.claimAssigned(), "isolated executor refused assignment claim");
                transport.register(execution);
                String request = transport.poll(execution);
                check(SystemClock.elapsedRealtime() < deadline, "Assignment expired before model open");
                if (request == null) {
                    check(supervisor.openAssignedModel(descriptor, digest, assignment.workload),
                        "isolated executor refused assigned GGUF");
                }
                return exerciseObserverTransport(supervisor, transport, execution, assignment.workload,
                    deadline, request, "1".equals(options.getString("observer_result")));
            }
            check(supervisor.openModel(descriptor, digest, true), "llama.cpp could not load verified GGUF");
            long deadline = SystemClock.elapsedRealtime() + 60_000;
            int decode;
            while ((decode = supervisor.decodeStatus()) == 0 && SystemClock.elapsedRealtime() < deadline) {
                Thread.sleep(25);
            }
            check(decode == 1, "isolated executor did not decode the prompt");
            check(supervisor.stop(), "could not submit STOP to llama.cpp executor");
            await(supervisor, ExecutionObservation.Phase.TERMINATED);
            return "PASS: isolated llama.cpp decode and STOP\n";
        }
    }

    private static ObserverTransport.Assignment awaitAssignment(
            Supervisor supervisor, ObserverTransport transport, String worker) throws Exception {
        long deadline = SystemClock.elapsedRealtime() + 60_000;
        while (SystemClock.elapsedRealtime() < deadline) {
            check(supervisor.phase() == ExecutionObservation.Phase.CONNECTED, "Executor was lost before assignment");
            ObserverTransport.Assignment assignment = transport.fetchAssignment(worker, supervisor.instanceId());
            if (assignment != null) {
                return assignment;
            }
            Thread.sleep(2000);
        }
        throw new IOException("Worker did not offer an active assignment");
    }

    private static String exerciseObserverTransport(
            Supervisor supervisor, ObserverTransport transport, StopObservation execution,
            AssignmentWorkload workload, long deadline, String request, boolean resultMode) throws Exception {
        // Poll during hashing/loading and generation; no synchronous model-open wait.
        while (request == null && SystemClock.elapsedRealtime() < deadline) {
            check(supervisor.phase() == ExecutionObservation.Phase.LOADING, "Executor was lost before STOP");
            request = transport.poll(execution);
            if (request != null) break;
            int status = supervisor.decodeStatus();
            check(status >= 0, "Assigned inference failed");
            if (resultMode && status == 2) throw new IOException("No legal assigned UCI");
            if (resultMode && status == 1) {
                String uci = supervisor.readResult();
                check(uci != null && workload.moves.contains(uci), "Illegal assigned UCI");
                request = transport.poll(execution);
                if (request != null) break;
                check(SystemClock.elapsedRealtime() < deadline, "Assignment expired before result exit");
                check(supervisor.finishResult(), "could not exit completed executor");
                await(supervisor, ExecutionObservation.Phase.COMPLETED);
                check(SystemClock.elapsedRealtime() < deadline, "Completion death observed too late");
                request = transport.poll(execution);
                if (request == null) {
                    try {
                        String state = transport.reportCompletion(execution, uci);
                        return "PASS: supervised result receipt " + state + "\n";
                    } catch (IOException rejected) {
                        // STOP may have won the transaction race. A different
                        // rejection is not authorization to send a STOP proof.
                        request = transport.poll(execution);
                        if (request == null) throw rejected;
                    }
                }
                check(SystemClock.elapsedRealtime() < deadline, "STOP after completion expired");
                // Planned exit already proved that this exact generation is dead.
                // Sign only the exact STOP request newly read from Arena.
                String digest = transport.reportTermination(execution, request);
                return "PASS: isolated completed executor STOP acknowledged for checkpoint " + digest + "\n";
            }
            Thread.sleep(2000);
        }
        check(request != null && SystemClock.elapsedRealtime() < deadline,
            "Arena did not request STOP within the assignment budget");
        check(supervisor.stop(), "could not submit Arena STOP to the registered executor");
        await(supervisor, ExecutionObservation.Phase.TERMINATED);
        // Reject late death: an isolated watchdog or expired Arena lease is not proof.
        check(SystemClock.elapsedRealtime() < deadline, "Termination not observed within assignment budget");
        String digest = transport.reportTermination(execution, request);
        return "PASS: isolated llama.cpp STOP acknowledged for checkpoint " + digest + "\n";
    }

    private static void writeFixture(File file, byte[] bytes) throws Exception {
        try (FileOutputStream stream = new FileOutputStream(file)) {
            stream.write(bytes);
        }
    }

    private static boolean open(Supervisor supervisor, File file, byte[] digest, int mode)
            throws Exception {
        try (ParcelFileDescriptor descriptor = ParcelFileDescriptor.open(file, mode)) {
            return supervisor.openModel(descriptor, digest, false);
        }
    }

    private static void launch(Supervisor supervisor) throws InterruptedException {
        check(supervisor.launch(), "isolated binding did not start");
        await(supervisor, ExecutionObservation.Phase.CONNECTED);
    }

    private static void await(Supervisor supervisor, ExecutionObservation.Phase expected)
            throws InterruptedException {
        long deadline = SystemClock.elapsedRealtime() + 10_000;
        while (supervisor.phase() != expected && SystemClock.elapsedRealtime() < deadline) {
            Thread.sleep(25);
        }
        check(supervisor.phase() == expected, "expected " + expected + ", got " + supervisor.phase());
    }

    private static void check(boolean condition, String reason) {
        if (!condition) {
            throw new AssertionError(reason);
        }
    }
}
