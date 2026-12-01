package pl.arena.stopprobe;

final class ExecutionObservation {
    enum Phase { BINDING, CONNECTED, CLAIMED, LOADING, READY, STOP_SENT, RESULT_EXIT_SENT, TERMINATED, COMPLETED, UNAVAILABLE }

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

    synchronized boolean claimed(Object candidate) {
        if (candidate != executor || phase != Phase.CONNECTED) return false;
        phase = Phase.CLAIMED;
        return true;
    }

    synchronized boolean loading(Object candidate) {
        if (candidate != executor || phase != Phase.CLAIMED) return false;
        phase = Phase.LOADING;
        return true;
    }

    synchronized boolean canStop() {
        return phase == Phase.CLAIMED || phase == Phase.LOADING || phase == Phase.READY;
    }

    synchronized boolean stopping(Object candidate) {
        if (candidate != executor || !canStop()) {
            return false;
        }
        phase = Phase.STOP_SENT;
        return true;
    }

    synchronized boolean finishing(Object candidate) {
        if (candidate != executor || phase != Phase.LOADING) return false;
        phase = Phase.RESULT_EXIT_SENT;
        return true;
    }

    synchronized void died(Object candidate) {
        if (executor != null && candidate == executor) {
            phase = phase == Phase.STOP_SENT ? Phase.TERMINATED
                : phase == Phase.RESULT_EXIT_SENT ? Phase.COMPLETED : Phase.UNAVAILABLE;
            executor = null;
        }
    }

    synchronized void abandon() {
        if (phase != Phase.TERMINATED && phase != Phase.COMPLETED) {
            phase = Phase.UNAVAILABLE;
        }
        executor = null;
    }
}
