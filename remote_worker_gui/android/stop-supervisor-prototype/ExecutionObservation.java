package pl.arena.stopprobe;

final class ExecutionObservation {
    enum Phase { BINDING, CONNECTED, READY, STOP_SENT, TERMINATED, UNAVAILABLE }

    private Phase phase = Phase.BINDING;
    private Object executor;

    synchronized Phase phase() {
        return phase;
    }

    synchronized boolean connected(Object candidate) {
        if (phase != Phase.BINDING) {
            abandon();
            return false;
        }
        executor = candidate;
        phase = Phase.CONNECTED;
        return true;
    }

    synchronized boolean ready(Object candidate) {
        if (candidate != executor || phase != Phase.CONNECTED) {
            return false;
        }
        phase = Phase.READY;
        return true;
    }

    synchronized boolean stopping(Object candidate) {
        if (candidate != executor || phase != Phase.READY) {
            return false;
        }
        phase = Phase.STOP_SENT;
        return true;
    }

    synchronized void died(Object candidate) {
        if (executor != null && candidate == executor) {
            phase = phase == Phase.STOP_SENT ? Phase.TERMINATED : Phase.UNAVAILABLE;
            executor = null;
        }
    }

    synchronized void abandon() {
        if (phase != Phase.TERMINATED) {
            phase = Phase.UNAVAILABLE;
        }
        executor = null;
    }
}
