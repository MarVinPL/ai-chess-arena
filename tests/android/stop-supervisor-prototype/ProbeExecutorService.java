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

    private String instance;
    private boolean realModel;

    private final Binder endpoint = new Binder() {
        @Override
        protected boolean onTransact(int code, Parcel data, Parcel reply, int flags)
                throws RemoteException {
            if (code != OPEN && code != EXIT && code != DECODE_STATUS) {
                return super.onTransact(code, data, reply, flags);
            }
            data.enforceInterface(DESCRIPTOR);
            String name = data.readString();
            if (code == OPEN) {
                byte[] digest = data.createByteArray();
                boolean useLlama = data.readInt() == 1;
                ParcelFileDescriptor fd = ParcelFileDescriptor.CREATOR.createFromParcel(data);
                boolean verified = verify(name, digest, useLlama, fd);
                reply.writeNoException();
                reply.writeInt(verified ? 1 : 0);
            } else if (code == EXIT) {
                exit(name);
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

    private synchronized boolean verify(
            String name, byte[] digest, boolean useLlama, ParcelFileDescriptor fd) {
        boolean pinned = false;
        try (ParcelFileDescriptor.AutoCloseInputStream input =
                 new ParcelFileDescriptor.AutoCloseInputStream(fd)) {
            if (instance != null || name == null || digest == null || digest.length != 32) {
                return false;
            }
            long remaining = fd.getStatSize();
            if (remaining < 4) {
                return false;
            }
            MessageDigest hash = MessageDigest.getInstance("SHA-256");
            byte[] buffer = new byte[128 * 1024];
            while (remaining > 0) {
                int count = input.read(buffer, 0, (int) Math.min(remaining, buffer.length));
                if (count < 1) {
                    return false;
                }
                hash.update(buffer, 0, count);
                remaining -= count;
            }
            if (input.read() != -1 || !MessageDigest.isEqual(digest, hash.digest())) {
                return false;
            }
            System.loadLibrary("arena_stop_probe");
            if (!pinGgufHeader(fd.getFd())) {
                return false;
            }
            pinned = true;
            if (useLlama) {
                System.loadLibrary("arena_stop_probe_llama");
                if (!openLlama(fd.getFd())) {
                    return false;
                }
                realModel = true;
                new Thread(ProbeExecutorService::runLlama, "stop-probe-llama").start();
            }
            instance = name;
            return true;
        } catch (IOException | NoSuchAlgorithmException | UnsatisfiedLinkError e) {
            return false;
        } finally {
            if (pinned && instance == null) {
                unpinGgufHeader();
            }
        }
    }

    private synchronized void exit(String name) {
        if (instance != null && instance.equals(name)) {
            Process.killProcess(Process.myPid());
        }
    }

    private synchronized int status(String name) {
        return realModel && instance.equals(name) ? decodeStatus() : -1;
    }

    private static native boolean pinGgufHeader(int fd);
    private static native void unpinGgufHeader();
    private static native boolean openLlama(int fd);
    private static native void runLlama();
    private static native int decodeStatus();
}
