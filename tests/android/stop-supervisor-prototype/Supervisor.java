package pl.arena.stopprobe;

import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.ServiceConnection;
import android.os.IBinder;
import android.os.Parcel;
import android.os.ParcelFileDescriptor;
import android.os.RemoteException;
import java.util.UUID;

final class Supervisor implements AutoCloseable, ServiceConnection {
    private final Context context;
    private final String instance = UUID.randomUUID().toString().replace("-", "");
    private final ExecutionObservation observation = new ExecutionObservation();
    private boolean bound;
    private IBinder executor;
    private IBinder.DeathRecipient deathRecipient;

    Supervisor(Context context) {
        this.context = context;
    }

    synchronized boolean launch() {
        if (bound || observation.phase() != ExecutionObservation.Phase.BINDING) {
            return false;
        }
        Intent intent = new Intent(context, ProbeExecutorService.class);
        bound = context.bindIsolatedService(
            intent, Context.BIND_AUTO_CREATE, instance, context.getMainExecutor(), this);
        if (!bound) {
            observation.abandon();
        }
        return bound;
    }

    @Override
    public synchronized void onServiceConnected(ComponentName component, IBinder binder) {
        if (!bound || !observation.connected(binder)) {
            return;
        }
        executor = binder;
        IBinder.DeathRecipient recipient = () -> observation.died(binder);
        try {
            binder.linkToDeath(recipient, 0);
            deathRecipient = recipient;
        } catch (RemoteException e) {
            observation.abandon();
        }
    }

    @Override
    public void onServiceDisconnected(ComponentName component) {
        // Android can notify this before the exact Binder's death callback.
    }

    @Override
    public void onBindingDied(ComponentName component) {
        observation.abandon();
    }

    @Override
    public void onNullBinding(ComponentName component) {
        observation.abandon();
    }

    ExecutionObservation.Phase phase() {
        return observation.phase();
    }

    String instanceId() {
        return instance;
    }

    boolean openModel(ParcelFileDescriptor readOnlyModel, byte[] sha256, boolean useLlama)
            throws RemoteException {
        return openModel(readOnlyModel, sha256, useLlama ? AssignmentWorkload.standaloneProbe() : null,
            useLlama ? 1 : 0);
    }

    synchronized boolean claimAssigned() throws RemoteException {
        if (phase() != ExecutionObservation.Phase.CONNECTED) return false;
        Parcel data = Parcel.obtain();
        Parcel reply = Parcel.obtain();
        try {
            data.writeInterfaceToken(ProbeExecutorService.DESCRIPTOR);
            data.writeString(instance);
            if (!executor.transact(ProbeExecutorService.CLAIM, data, reply, 0)) return false;
            reply.readException();
            return reply.readInt() == 1 && observation.claimed(executor);
        } finally {
            reply.recycle();
            data.recycle();
        }
    }

    boolean openAssignedModel(ParcelFileDescriptor readOnlyModel, byte[] sha256,
                              AssignmentWorkload workload) throws RemoteException {
        if (workload == null) {
            throw new IllegalArgumentException("Missing Arena workload");
        }
        return openModel(readOnlyModel, sha256, workload, 2);
    }

    private boolean openModel(ParcelFileDescriptor readOnlyModel, byte[] sha256,
                              AssignmentWorkload workload, int mode) throws RemoteException {
        IBinder binder;
        synchronized (this) {
            if (phase() != (mode == 2 ? ExecutionObservation.Phase.CLAIMED
                    : ExecutionObservation.Phase.CONNECTED)) {
                return false;
            }
            binder = executor;
        }
        Parcel data = Parcel.obtain();
        Parcel reply = Parcel.obtain();
        try {
            data.writeInterfaceToken(ProbeExecutorService.DESCRIPTOR);
            data.writeString(instance);
            data.writeByteArray(sha256);
            data.writeInt(mode);
            if (workload != null) {
                data.writeInt(workload.version);
                data.writeString(workload.variant);
                data.writeString(workload.fen);
                data.writeStringList(workload.moves);
                data.writeInt(workload.maxTokens);
                data.writeInt(workload.timeoutSeconds);
            }
            readOnlyModel.writeToParcel(data, 0);
            if (!binder.transact(ProbeExecutorService.OPEN, data, reply, 0)) {
                return false;
            }
            reply.readException();
            return reply.readInt() == 1 && (mode == 2 ? observation.loading(binder) : observation.ready(binder));
        } finally {
            reply.recycle();
            data.recycle();
        }
    }

    int decodeStatus() throws RemoteException {
        IBinder binder;
        synchronized (this) {
            if (phase() != ExecutionObservation.Phase.READY
                    && phase() != ExecutionObservation.Phase.LOADING) {
                return -1;
            }
            binder = executor;
        }
        Parcel data = Parcel.obtain();
        Parcel reply = Parcel.obtain();
        try {
            data.writeInterfaceToken(ProbeExecutorService.DESCRIPTOR);
            data.writeString(instance);
            if (!binder.transact(ProbeExecutorService.DECODE_STATUS, data, reply, 0)) {
                return -1;
            }
            reply.readException();
            return reply.readInt();
        } finally {
            reply.recycle();
            data.recycle();
        }
    }

    synchronized String readResult() throws RemoteException {
        if (phase() != ExecutionObservation.Phase.LOADING) return null;
        Parcel data = Parcel.obtain();
        Parcel reply = Parcel.obtain();
        try {
            data.writeInterfaceToken(ProbeExecutorService.DESCRIPTOR);
            data.writeString(instance);
            if (!executor.transact(ProbeExecutorService.RESULT, data, reply, 0)) return null;
            reply.readException();
            return reply.readString();
        } finally {
            reply.recycle();
            data.recycle();
        }
    }

    synchronized boolean finishResult() throws RemoteException {
        synchronized (observation) {
            if (phase() != ExecutionObservation.Phase.LOADING) return false;
            try {
                if (requestExit()) return observation.finishing(executor);
            } catch (RemoteException e) {
                observation.abandon();
                throw e;
            }
            observation.abandon();
            return false;
        }
    }

    synchronized boolean stop() throws RemoteException {
        // Serialize the death callback with submission of the one-way transaction.
        synchronized (observation) {
            if (!observation.canStop()) {
                return false;
            }
            try {
                if (requestExit()) {
                    return observation.stopping(executor);
                }
            } catch (RemoteException e) {
                observation.abandon();
                throw e;
            }
            observation.abandon();
            return false;
        }
    }

    // Test control for an unexpected exit while no STOP is pending.
    synchronized boolean exitWithoutStop() throws RemoteException {
        if (phase() != ExecutionObservation.Phase.READY) {
            return false;
        }
        return requestExit();
    }

    private boolean requestExit() throws RemoteException {
        Parcel data = Parcel.obtain();
        try {
            data.writeInterfaceToken(ProbeExecutorService.DESCRIPTOR);
            data.writeString(instance);
            return executor.transact(ProbeExecutorService.EXIT, data, null, IBinder.FLAG_ONEWAY);
        } finally {
            data.recycle();
        }
    }

    @Override
    public synchronized void close() {
        observation.abandon();
        if (deathRecipient != null) {
            executor.unlinkToDeath(deathRecipient, 0);
            deathRecipient = null;
        }
        if (bound) {
            context.unbindService(this);
            bound = false;
        }
    }
}
