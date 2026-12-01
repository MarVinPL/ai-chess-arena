package pl.arena.stopprobe;

import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;

public final class AssignmentWorkloadTest {
    private static final String FEN = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1";

    private static void reject(Runnable test) {
        try {
            test.run();
        } catch (IllegalArgumentException expected) {
            return;
        }
        throw new AssertionError("Invalid workload accepted");
    }

    public static void main(String[] args) {
        List<String> moves = new ArrayList<>(List.of("d7d5", "e7e5"));
        AssignmentWorkload workload = new AssignmentWorkload(
            4, "standard", FEN, moves, 32, 600);
        moves.clear();
        if (!workload.prompt.contains(FEN) || !workload.prompt.contains("d7d5, e7e5")
                || workload.moves.size() != 2 || workload.maxTokens != 32
                || workload.generationTokens() != 16 || workload.timeoutSeconds != 600) {
            throw new AssertionError("Assignment changed");
        }
        reject(() -> new AssignmentWorkload(3, "standard", FEN, List.of("e7e5"), 1, 1));
        reject(() -> new AssignmentWorkload(4, "elimination", FEN, List.of("e7e5"), 1, 1));
        reject(() -> new AssignmentWorkload(4, "standard", FEN+"\n", List.of("e7e5"), 1, 1));
        reject(() -> new AssignmentWorkload(4, "standard", FEN, List.of("e7e5", "e7e5"), 1, 1));
        reject(() -> new AssignmentWorkload(4, "standard", FEN, List.of("e7e9"), 1, 1));
        reject(() -> new AssignmentWorkload(4, "standard", FEN, List.of("e7e5"), 0, 1));
        reject(() -> new AssignmentWorkload(4, "standard", FEN, List.of("e7e5"), 1, 601));
        reject(() -> new AssignmentWorkload(4, "standard", FEN, List.of("e7e5", "d7d5"), 1, 1));
        if (!"e7e5".equals(workload.legalResult(" e7e5\n".getBytes(StandardCharsets.US_ASCII)))
                || workload.legalResult("e7e4".getBytes(StandardCharsets.US_ASCII)) != null
                || workload.legalResult("e7e5 d7d5".getBytes(StandardCharsets.US_ASCII)) != null
                || workload.legalResult(new byte[]{'e','7','e','5',0}) != null
                || workload.legalResult(new byte[]{'e','7','e','5',(byte)255}) != null) {
            throw new AssertionError("Invalid generated UCI admitted");
        }
        System.out.println("PASS: exact v4 observer workload and legal result");
    }
}
