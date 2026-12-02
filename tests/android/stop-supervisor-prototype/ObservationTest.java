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
        ExecutionObservation beforeLoad = new ExecutionObservation();
        check(beforeLoad.connected(first));
        check(!beforeLoad.canStop());
        check(beforeLoad.claimed(first));
        check(!beforeLoad.loading(second));
        check(beforeLoad.stopping(first));
        check(!beforeLoad.loading(first));
        beforeLoad.died(first);
        check(beforeLoad.phase() == ExecutionObservation.Phase.TERMINATED);

        ExecutionObservation loading = new ExecutionObservation();
        check(loading.connected(first));
        check(loading.claimed(first));
        check(loading.loading(first));
        check(!loading.ready(first));
        check(loading.stopping(first));
        loading.died(second);
        check(loading.phase() == ExecutionObservation.Phase.STOP_SENT);
        loading.died(first);
        check(loading.phase() == ExecutionObservation.Phase.TERMINATED);

        ExecutionObservation expired = new ExecutionObservation();
        check(expired.connected(first));
        check(expired.claimed(first));
        check(expired.loading(first));
        expired.abandon();
        expired.died(first);
        check(expired.phase() == ExecutionObservation.Phase.UNAVAILABLE);

        ExecutionObservation normal = new ExecutionObservation();
        check(normal.connected(first));
        check(normal.claimed(first));
        check(normal.loading(first));
        check(!normal.finishing(second));
        check(normal.finishing(first));
        check(!normal.stopping(first));
        normal.died(second);
        check(normal.phase() == ExecutionObservation.Phase.RESULT_EXIT_SENT);
        normal.died(first);
        check(normal.phase() == ExecutionObservation.Phase.COMPLETED);
        normal.abandon();
        check(normal.phase() == ExecutionObservation.Phase.COMPLETED);
        System.out.println("PASS: 9 STOP supervisor state scenarios");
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
