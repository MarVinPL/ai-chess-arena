package pl.arena.stopprobe;

import android.app.Activity;
import android.app.Instrumentation;
import android.content.ComponentName;
import android.os.Bundle;
import android.os.ParcelFileDescriptor;
import android.os.SystemClock;
import java.io.File;
import java.io.FileOutputStream;
import java.security.MessageDigest;

public final class StopProbeTest extends Instrumentation {
    private String modelSha256;

    @Override
    public void onCreate(Bundle arguments) {
        super.onCreate(arguments);
        modelSha256 = arguments == null ? null : arguments.getString("model_sha256");
        start();
    }

    @Override
    public void onStart() {
        Bundle result = new Bundle();
        int status = Activity.RESULT_CANCELED;
        try {
            exerciseIsolation();
            if (modelSha256 != null) {
                exerciseRealExecutor();
            }
            String message = modelSha256 == null ? "" : "PASS: isolated llama.cpp decode and STOP\n";
            result.putString("stream", "PASS: isolated GGUF descriptor and STOP supervisor\n" + message);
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

    private void exerciseRealExecutor() throws Exception {
        check(modelSha256.matches("[a-f0-9]{64}"), "invalid expected model SHA-256");
        byte[] digest = new byte[32];
        for (int i = 0; i < digest.length; i++) {
            digest[i] = (byte) Integer.parseInt(modelSha256.substring(2 * i, 2 * i + 2), 16);
        }
        File model = new File(getTargetContext().getFilesDir(), "probe-model.gguf");
        try (Supervisor supervisor = new Supervisor(getTargetContext());
             ParcelFileDescriptor descriptor = ParcelFileDescriptor.open(model, ParcelFileDescriptor.MODE_READ_ONLY)) {
            launch(supervisor);
            check(supervisor.openModel(descriptor, digest, true), "llama.cpp could not load verified GGUF");
            long deadline = SystemClock.elapsedRealtime() + 60_000;
            int decode;
            while ((decode = supervisor.decodeStatus()) == 0 && SystemClock.elapsedRealtime() < deadline) {
                Thread.sleep(25);
            }
            check(decode == 1, "isolated executor did not decode the prompt");
            check(supervisor.stop(), "could not submit STOP to llama.cpp executor");
            await(supervisor, ExecutionObservation.Phase.TERMINATED);
        }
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
