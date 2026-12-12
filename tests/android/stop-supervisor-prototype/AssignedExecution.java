package pl.arena.stopprobe;

import android.os.SystemClock;
import java.io.IOException;

final class AssignedExecution {
    private AssignedExecution() { }

    static String run(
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

    static void await(Supervisor supervisor, ExecutionObservation.Phase expected)
            throws InterruptedException, IOException {
        long deadline = SystemClock.elapsedRealtime() + 10_000;
        while (supervisor.phase() != expected && SystemClock.elapsedRealtime() < deadline) Thread.sleep(25);
        check(supervisor.phase() == expected, "Unexpected executor phase");
    }

    private static void check(boolean ok, String reason) throws IOException {
        if (!ok) throw new IOException(reason);
    }
}
