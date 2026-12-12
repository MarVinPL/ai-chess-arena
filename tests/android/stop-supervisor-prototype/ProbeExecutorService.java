package pl.arena.stopprobe;

import android.app.Service;
import android.content.Intent;
import android.os.Binder;
import android.os.IBinder;
import android.os.Parcel;
import android.os.ParcelFileDescriptor;
import android.os.Process;
import android.os.RemoteException;
import java.io.IOException;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;

public final class ProbeExecutorService extends Service {
    static final String DESCRIPTOR = "pl.arena.stopprobe.Executor";
    static final int OPEN = IBinder.FIRST_CALL_TRANSACTION;
    static final int EXIT = OPEN + 1;
    static final int DECODE_STATUS = OPEN + 2;
    static final int CLAIM = OPEN + 3;
    static final int RESULT = OPEN + 4;

    private String instance;
    private volatile boolean realModel;
    private boolean assignedClaim;
    private boolean assignedStarted;
    private volatile boolean assignedFailed;
    private volatile boolean assignedFinished;
    private volatile String assignedResult;

    private final Binder endpoint = new Binder() {
        @Override
        protected boolean onTransact(int code, Parcel data, Parcel reply, int flags)
                throws RemoteException {
            if (code != OPEN && code != EXIT && code != DECODE_STATUS && code != CLAIM && code != RESULT) {
                return super.onTransact(code, data, reply, flags);
            }
            data.enforceInterface(DESCRIPTOR);
            String name = data.readString();
            if (code == CLAIM) {
                reply.writeNoException();
                reply.writeInt(claim(name) ? 1 : 0);
            } else if (code == OPEN) {
                byte[] digest = data.createByteArray();
                int mode = data.readInt();
                if (mode < 0 || mode > 2) {
                    throw new IllegalArgumentException("Unknown executor mode");
                }
                AssignmentWorkload workload = mode == 0 ? null : new AssignmentWorkload(
                    data.readInt(), data.readString(), data.readString(),
                    data.createStringArrayList(), data.readInt(), data.readInt());
                ParcelFileDescriptor fd = ParcelFileDescriptor.CREATOR.createFromParcel(data);
                boolean verified = mode == 2 ? startAssigned(name, digest, workload, fd)
                    : verifyStandalone(name, digest, workload, fd);
                reply.writeNoException();
                reply.writeInt(verified ? 1 : 0);
            } else if (code == EXIT) {
                exit(name);
            } else if (code == RESULT) {
                reply.writeNoException();
                reply.writeString(result(name));
            } else {
                reply.writeNoException();
                reply.writeInt(status(name));
            }
            return true;
        }
    };

    @Override
    public IBinder onBind(Intent intent) {
        return endpoint;
    }

    private synchronized boolean claim(String name) {
        if (instance != null || name == null || !name.matches("[a-f0-9]{32}")) return false;
        instance = name;
        assignedClaim = true;
        return true;
    }

    private synchronized boolean startAssigned(
            String name, byte[] digest, AssignmentWorkload workload, ParcelFileDescriptor fd) {
        if (!assignedClaim || assignedStarted || !instance.equals(name)
                || digest == null || digest.length != 32 || workload == null) {
            try { fd.close(); } catch (IOException ignored) { }
            return false;
        }
        // Claim the sole owner before scheduling it. EXIT never waits for hashing,
        // model loading or inference. Binder death remains the only STOP proof.
        assignedStarted = true;
        Thread watchdog = new Thread(() -> {
            try {
                Thread.sleep(workload.timeoutSeconds * 1000L);
                Process.killProcess(Process.myPid());
            } catch (InterruptedException cancelled) {
                Thread.currentThread().interrupt();
            }
        }, "assigned-executor-deadline");
        watchdog.start();
        new Thread(() -> {
            if (!openVerified(digest, workload, fd)) {
                assignedFailed = true;
                return;
            }
            byte[] generated = runLlama(workload.prompt, workload.generationTokens(), false);
            if (generated == null) {
                assignedFailed = true;
            } else {
                assignedResult = workload.legalResult(generated);
                assignedFinished = true;
            }
        }, "assigned-executor-owner").start();
        return true;
    }

    private synchronized boolean verifyStandalone(
            String name, byte[] digest, AssignmentWorkload workload, ParcelFileDescriptor fd) {
        if (instance != null || name == null || digest == null || digest.length != 32) {
            try { fd.close(); } catch (IOException ignored) { }
            return false;
        }
        if (!openVerified(digest, workload, fd)) return false;
        instance = name;
        if (workload != null) {
            new Thread(() -> runLlama(workload.prompt, workload.generationTokens(), true),
                "stop-probe-llama").start();
        }
        return true;
    }

    // One owner only; never called under the service monitor for assigned work.
    private boolean openVerified(
            byte[] digest, AssignmentWorkload workload, ParcelFileDescriptor fd) {
        boolean pinned = false;
        boolean opened = false;
        try (ParcelFileDescriptor.AutoCloseInputStream input =
                 new ParcelFileDescriptor.AutoCloseInputStream(fd)) {
            long remaining = fd.getStatSize();
            if (remaining < 4) return false;
            MessageDigest hash = MessageDigest.getInstance("SHA-256");
            byte[] buffer = new byte[128 * 1024];
            while (remaining > 0) {
                int count = input.read(buffer, 0, (int) Math.min(remaining, buffer.length));
                if (count < 1) return false;
                hash.update(buffer, 0, count);
                remaining -= count;
            }
            if (input.read() != -1 || !MessageDigest.isEqual(digest, hash.digest())) return false;
            System.loadLibrary("arena_stop_probe");
            if (!pinGgufHeader(fd.getFd())) return false;
            pinned = true;
            if (workload != null) {
                System.loadLibrary("arena_stop_probe_llama");
                if (!openLlama(fd.getFd())) return false;
                realModel = true;
            }
            opened = true;
            return true;
        } catch (IOException | NoSuchAlgorithmException | UnsatisfiedLinkError e) {
            return false;
        } finally {
            if (pinned && !opened) unpinGgufHeader();
        }
    }

    private synchronized void exit(String name) {
        if (instance != null && instance.equals(name)) {
            Process.killProcess(Process.myPid());
        }
    }

    private synchronized int status(String name) {
        if (instance == null || !instance.equals(name) || assignedFailed) return -1;
        if (assignedClaim) return !assignedFinished ? 0 : assignedResult == null ? 2 : 1;
        return realModel ? decodeStatus() : -1;
    }

    private synchronized String result(String name) {
        return assignedClaim && assignedFinished && !assignedFailed
            && instance.equals(name) ? assignedResult : null;
    }

    private static native boolean pinGgufHeader(int fd);
    private static native void unpinGgufHeader();
    private static native boolean openLlama(int fd);
    private static native byte[] runLlama(String prompt, int maxTokens, boolean repeat);
    private static native int decodeStatus();
}
