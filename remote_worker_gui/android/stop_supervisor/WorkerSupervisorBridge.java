package pl.marvin.aichessarena.worker;

import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.ServiceConnection;
import android.os.IBinder;
import android.os.Looper;
import android.os.Parcel;
import android.os.ParcelFileDescriptor;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import pl.arena.stopprotocol.StopPeer;

/** Native-only bridge. No Worker token, raw lease or model path crosses Binder. */
public final class WorkerSupervisorBridge {
    private static final ComponentName COMPONENT = new ComponentName(StopPeer.SUPERVISOR, StopPeer.SERVICE);
    private static Binding active;

    private WorkerSupervisorBridge() { }

    private static final class Binding implements ServiceConnection {
        final Context context;
        final String lease;
        final CountDownLatch connected = new CountDownLatch(1);
        volatile IBinder binder;
        boolean bound;

        Binding(Context context, String lease) {
            this.context = context.getApplicationContext();
            this.lease = lease;
        }
        public void onServiceConnected(ComponentName name, IBinder peer) {
            if (COMPONENT.equals(name)) binder = peer;
            connected.countDown();
        }
        public void onServiceDisconnected(ComponentName name) { binder = null; }
        public void onBindingDied(ComponentName name) { binder = null; connected.countDown(); }
        public void onNullBinding(ComponentName name) { binder = null; connected.countDown(); }
        void close() {
            if (bound) { context.unbindService(this); bound = false; }
        }
    }

    public static boolean checkPeer(Context context, String cert) {
        try {
            StopPeer.verify(context, StopPeer.SUPERVISOR, cert);
            return true;
        } catch (Exception denied) { return false; }
    }

    // Called on a blocking native owner, never the main/UI thread.
    public static synchronized boolean transfer(Context context, String cert, String origin,
            String worker, String job, String lease, String model, long size, int rawFd) throws Exception {
        return request(context, cert, origin, worker, job, lease, model, size, rawFd, StopPeer.HANDOFF);
    }

    public static synchronized boolean recover(Context context, String cert, String origin,
            String worker, String job, String lease) throws Exception {
        return request(context, cert, origin, worker, job, lease, "", 0, -1, StopPeer.RECOVER);
    }

    private static boolean request(Context context, String cert, String origin, String worker,
            String job, String lease, String model, long size, int rawFd, int operation) throws Exception {
        if (Looper.myLooper() == Looper.getMainLooper()) throw new IllegalStateException("Blocking handoff on UI");
        StopPeer.verify(context, StopPeer.SUPERVISOR, cert);
        StopPeer.decode(lease);
        if (active != null && !lease.equals(active.lease)) throw new SecurityException("Unreconciled handoff");
        if (active != null && (active.binder == null || !active.binder.isBinderAlive())) {
            active.close();
            active = null;
        }
        if (active == null) {
            Binding connection = new Binding(context, lease);
            active = connection;
            connection.bound = connection.context.bindService(new Intent().setComponent(COMPONENT),
                connection, Context.BIND_AUTO_CREATE);
            if (!connection.bound || !connection.connected.await(5, TimeUnit.SECONDS) || connection.binder == null) {
                connection.close();
                active = null;
                return false;
            }
        }
        StopPeer.verify(context, StopPeer.SUPERVISOR, cert);
        IBinder peer = active.binder;
        if (peer == null || !peer.isBinderAlive()) return false;
        Parcel data = Parcel.obtain();
        Parcel reply = Parcel.obtain();
        try {
            data.writeInterfaceToken(StopPeer.INTERFACE);
            data.writeString(origin);
            data.writeString(worker);
            data.writeString(job);
            data.writeString(lease);
            if (operation == StopPeer.HANDOFF) {
                StopPeer.decode(model);
                try (ParcelFileDescriptor fd = ParcelFileDescriptor.fromFd(rawFd)) {
                    if (fd.getStatSize() != size || size < 4) return false;
                    data.writeString(model);
                    data.writeLong(size);
                    fd.writeToParcel(data, 0);
                    if (!peer.transact(operation, data, reply, 0)) return false;
                }
            } else if (!peer.transact(operation, data, reply, 0)) return false;
            reply.readException();
            return reply.readInt() == 1;
        } finally {
            reply.recycle();
            data.recycle();
        }
    }

    // Native caller requires verified historical Arena termination before calling.
    public static synchronized void release(String lease) {
        if (active != null && lease.equals(active.lease)) {
            active.close();
            active = null;
        }
    }
}
