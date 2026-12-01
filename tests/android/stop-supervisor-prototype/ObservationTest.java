package pl.arena.stopprobe;

final class ObservationTest {
    public static void main(String[] args) {
        Object first = new Object();
        Object second = new Object();

        ExecutionObservation pending = ready(first);
        check(!pending.stopping(second));
        check(pending.stopping(first));
        pending.died(second);
        check(pending.phase() == ExecutionObservation.Phase.STOP_SENT);
        pending.died(first);
        check(pending.phase() == ExecutionObservation.Phase.TERMINATED);
        check(!pending.connected(second));
        check(pending.phase() == ExecutionObservation.Phase.TERMINATED);

        ExecutionObservation unexpectedExit = ready(first);
        unexpectedExit.died(first);
        check(unexpectedExit.phase() == ExecutionObservation.Phase.UNAVAILABLE);

        ExecutionObservation lostBinding = ready(first);
        check(lostBinding.stopping(first));
        lostBinding.abandon();
        lostBinding.died(first);
        check(lostBinding.phase() == ExecutionObservation.Phase.UNAVAILABLE);

        ExecutionObservation replaced = ready(first);
        check(replaced.stopping(first));
        check(!replaced.connected(second));
        replaced.died(first);
        replaced.died(second);
        check(replaced.phase() == ExecutionObservation.Phase.UNAVAILABLE);

        ExecutionObservation restarted = ready(second);
        restarted.died(first);
        check(restarted.phase() == ExecutionObservation.Phase.READY);
        check(restarted.stopping(second));
        restarted.died(second);
        check(restarted.phase() == ExecutionObservation.Phase.TERMINATED);
        System.out.println("PASS: 5 STOP supervisor state scenarios");
    }

    private static ExecutionObservation ready(Object executor) {
        ExecutionObservation state = new ExecutionObservation();
        check(state.connected(executor));
        check(state.ready(executor));
        return state;
    }

    private static void check(boolean condition) {
        if (!condition) {
            throw new AssertionError();
        }
    }
}
