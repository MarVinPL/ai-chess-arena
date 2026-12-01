package pl.arena.stopprobe;

import java.security.MessageDigest;
import java.util.HexFormat;

final class StopObservationTest {
    public static void main(String[] args) throws Exception {
        StopObservation execution = new StopObservation("worker_demo", "job_demo_1",
            "a".repeat(64), "b".repeat(32));
        check(execution.signedBytes("started", null),
            "9a46c1f099b1d0043e76f2717e427f8fc4f3f3a446d3c0dd79717d3367a579e6");
        check(execution.signedBytes("poll", null),
            "30cf00c586e90a83871f9a46d3acbe6af134608c8d3963132c5b1d68e14cbe68");
        check(execution.signedBytes("terminated", "c".repeat(32)),
            "979cdd26ce1095e96ff184abd1be24e72affbfb40f7565dbe72c26d63095ecc5");
        System.out.println("PASS: 3 Android/Arena STOP observation vectors");
    }

    private static void check(byte[] bytes, String expected) throws Exception {
        String digest = HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(bytes));
        if (!expected.equals(digest)) {
            throw new AssertionError("STOP observation differs from the Arena protocol");
        }
    }
}
