package pl.arena.stopprobe;

import java.security.MessageDigest;
import java.util.HexFormat;

final class StopObservationTest {
    public static void main(String[] args) throws Exception {
        StopObservation execution = new StopObservation("worker_demo", "job_demo_1",
            "a".repeat(64), "b".repeat(32));
        check(StopObservation.signedBytes("assignment", StopObservation.assignmentFields("worker_demo", "b".repeat(32))),
            "f1170e12653b249b642b1feddeef4dd34cf773a80f994c54049df11bca1dbb91");
        check(StopObservation.signedBytes("started", execution.fields("started", null)),
            "9a46c1f099b1d0043e76f2717e427f8fc4f3f3a446d3c0dd79717d3367a579e6");
        check(StopObservation.signedBytes("stop_claim", execution.fields("stop_claim", null)),
            "d21590f88ca1ae73bbb4dfe99ee174847c892bc2186b415f5b0a37281b17b031");
        check(StopObservation.signedBytes("poll", execution.fields("poll", null)),
            "30cf00c586e90a83871f9a46d3acbe6af134608c8d3963132c5b1d68e14cbe68");
        check(StopObservation.signedBytes("terminated", execution.fields("terminated", "c".repeat(32))),
            "979cdd26ce1095e96ff184abd1be24e72affbfb40f7565dbe72c26d63095ecc5");
        check(StopObservation.signedBytes("completed", execution.fields("completed", "e2e4")),
            "256730fd4eec5c2258f442085c2fee58c60bf2205ca8658f5a2d9fa765964efc");
        System.out.println("PASS: 6 Android/Arena STOP observation vectors");
    }

    private static void check(byte[] bytes, String expected) throws Exception {
        String digest = HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(bytes));
        if (!expected.equals(digest)) {
            throw new AssertionError("STOP observation differs from the Arena protocol");
        }
    }
}
