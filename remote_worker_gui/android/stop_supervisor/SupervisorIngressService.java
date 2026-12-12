package pl.arena.stopprobe;

import android.app.Service;
import android.content.Intent;
import android.os.Binder;
import android.os.IBinder;
import android.os.Parcel;
import android.os.ParcelFileDescriptor;
import android.os.RemoteException;
import android.os.SystemClock;
import java.io.IOException;
import java.util.concurrent.atomic.AtomicReference;
import pl.arena.stopprotocol.StopPeer;

/** Separate non-debuggable APK/UID. The Worker can only submit a verified
 * descriptor and recover an exact generation, never request a signature. */
public final class SupervisorIngressService extends Service {
    private static final AtomicReference<String> OWNER = new AtomicReference<>();

    private final Binder endpoint = new Binder() {
        @Override protected boolean onTransact(int code, Parcel data, Parcel reply, int flags)
                throws RemoteException {
            if (code != StopPeer.HANDOFF && code != StopPeer.RECOVER) {
                return super.onTransact(code, data, reply, flags);
            }
            // Authenticate the actual Binder caller before reading its fields.
            try {
                int uid = StopPeer.verify(SupervisorIngressService.this, StopPeer.WORKER, SupervisorConfig.WORKER_CERT);
                if (Binder.getCallingUid() != uid) throw new SecurityException("Wrong caller UID");
                data.enforceInterface(StopPeer.INTERFACE);
                String origin = data.readString(), worker = data.readString();
                String job = data.readString(), lease = data.readString();
                if (!SupervisorConfig.ORIGIN.equals(origin) || !SupervisorConfig.WORKER_ID.equals(worker)
                        || job == null || !job.matches("[A-Za-z0-9_-]{8,96}")
                        || lease == null || !StopObservation.DIGEST.matcher(lease).matches()) {
                    throw new SecurityException("Wrong handoff identity");
                }
                boolean accepted;
                if (code == StopPeer.HANDOFF) {
                    String model = data.readString();
                    long size = data.readLong();
                    ParcelFileDescriptor fd = ParcelFileDescriptor.CREATOR.createFromParcel(data);
                    try {
                        data.enforceNoDataAvail();
                        if (model == null || !StopObservation.DIGEST.matcher(model).matches()
                                || size < 4 || fd.getStatSize() != size) throw new IOException("Wrong model metadata");
                        accepted = schedule(worker, job, lease, model, fd);
                        if (accepted) fd = null; // ownership transferred, including duplicate handling
                    } finally {
                        if (fd != null) fd.close();
                    }
                } else {
                    data.enforceNoDataAvail();
                    accepted = schedule(worker, job, lease, null, null);
                }
                reply.writeNoException();
                reply.writeInt(accepted ? 1 : 0);
                return true;
            } catch (Exception denied) {
                reply.writeException(new SecurityException("STOP handoff refused"));
                return true;
            }
        }
    };

    @Override public IBinder onBind(Intent intent) { return endpoint; }

    private static void stopBeforeLoad(Supervisor supervisor, ObserverTransport transport,
                                       StopObservation execution) throws Exception {
        // This distinct signed event is accepted only for an already offered
        // exact lease with an active STOP and no replacement of an old owner.
        transport.registerStopClaim(execution);
        String request = transport.poll(execution);
        if (request == null || !supervisor.stop()) return;
        AssignedExecution.await(supervisor, ExecutionObservation.Phase.TERMINATED);
        transport.reportTermination(execution, request);
    }

    private boolean schedule(String worker, String job, String lease, String model, ParcelFileDescriptor fd) {
        if (!OWNER.compareAndSet(null, lease)) {
            if (!lease.equals(OWNER.get())) return false;
            if (fd != null) try { fd.close(); } catch (IOException ignored) { }
            return true; // same in-process owner, never duplicate execution
        }
        try {
            new Thread(() -> {
                try (ParcelFileDescriptor owned = fd) {
                    ObserverTransport transport = new ObserverTransport(SupervisorConfig.ORIGIN, this);
                    if (transport.replay(worker, job, lease)) return;
                    try (Supervisor supervisor = new Supervisor(getApplicationContext())) {
                        if (!supervisor.launch()) return;
                        AssignedExecution.await(supervisor, ExecutionObservation.Phase.CONNECTED);
                        StopObservation execution = new StopObservation(worker, job, lease, supervisor.instanceId());
                        // No model may be opened until Arena registers this exact Binder.
                        if (!supervisor.claimAssigned()) return;
                        ObserverTransport.Assignment assignment = owned == null ? null
                            : transport.fetchAssignment(worker, supervisor.instanceId());
                        if (assignment == null) {
                            stopBeforeLoad(supervisor, transport, execution);
                            return;
                        }
                        if (!job.equals(assignment.execution.jobId())
                                || !lease.equals(assignment.execution.leaseDigest())
                                || !model.equals(assignment.modelSha256)) return;
                        long deadline = SystemClock.elapsedRealtime() + assignment.workload.timeoutSeconds * 1000L;
                        try {
                            transport.register(execution);
                        } catch (IOException rejected) {
                            // Only the signed STOP-only registration is allowed
                            // if STOP won the race before ordinary registration.
                            stopBeforeLoad(supervisor, transport, execution);
                            return;
                        }
                        String request = transport.poll(execution);
                        if (SystemClock.elapsedRealtime() >= deadline) return;
                        if (request == null && !supervisor.openAssignedModel(
                                owned, StopPeer.decode(model), assignment.workload)) return;
                        AssignedExecution.run(supervisor, transport, execution,
                            assignment.workload, deadline, request, true);
                    }
                } catch (Exception unavailable) {
                    // Unknown is fenced. No synthetic death, STOP ACK or retry with
                    // a replacement Binder; Arena rejects re-registration of a lease.
                } finally {
                    OWNER.compareAndSet(lease, null);
                }
            }, "arena-supervisor-owner").start();
            return true;
        } catch (RuntimeException failed) {
            OWNER.compareAndSet(lease, null);
            return false;
        }
    }
}
