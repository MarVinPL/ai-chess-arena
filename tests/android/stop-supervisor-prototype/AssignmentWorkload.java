package pl.arena.stopprobe;

import java.nio.charset.StandardCharsets;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;

/** Typed, bounded workload reconstructed independently across the isolated Binder. */
final class AssignmentWorkload {
    final int version;
    final String variant;
    final String fen;
    final List<String> moves;
    final int maxTokens;
    final int timeoutSeconds;
    final String prompt;

    AssignmentWorkload(int version, String variant, String fen, List<String> moves,
                       int maxTokens, int timeoutSeconds) {
        if (version != 4 || !"standard".equals(variant)
                || fen == null || fen.length() > 120 || !fen.matches("[A-Za-z0-9/ -]+")
                || fen.split(" ", -1).length != 6 || moves == null || moves.isEmpty()
                || moves.size() > 256 || maxTokens < 1 || maxTokens > 1024
                || timeoutSeconds < 1 || timeoutSeconds > 600) {
            throw new IllegalArgumentException("Invalid or unsupported observer workload");
        }
        List<String> copy = new ArrayList<>(moves);
        String previous = null;
        for (String move : copy) {
            if (move == null || !move.matches("[a-h][1-8][a-h][1-8][qrbn]?")
                    || (previous != null && previous.compareTo(move) >= 0)) {
                throw new IllegalArgumentException("Invalid ordered legal moves");
            }
            previous = move;
        }
        this.version = version;
        this.variant = variant;
        this.fen = fen;
        this.moves = Collections.unmodifiableList(copy);
        this.maxTokens = maxTokens;
        this.timeoutSeconds = timeoutSeconds;
        this.prompt = "You are playing chess. Output only ONE move from the legal list in UCI notation. "
            + "FEN: " + fen + "\nLegal UCI moves: " + String.join(", ", copy) + "\nUCI:";
        if (prompt.length() > 8192) {
            throw new IllegalArgumentException("Observer prompt too large");
        }
    }

    // Accept exactly one legal ASCII UCI after the native owner closed its model.
    String legalResult(byte[] raw) {
        if (raw == null || raw.length == 0 || raw.length > 127) return null;
        for (byte value : raw) if (value < 0) return null;
        Matcher match = Pattern.compile("\\s*([a-h][1-8][a-h][1-8][qrbn]?)\\s*")
            .matcher(new String(raw, StandardCharsets.US_ASCII));
        return match.matches() && moves.contains(match.group(1)) ? match.group(1) : null;
    }

    int generationTokens() {
        return Math.min(maxTokens, 16);
    }

    static AssignmentWorkload standaloneProbe() {
        return new AssignmentWorkload(4, "standard",
            "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
            List.of("d2d4", "e2e4"), 16, 60);
    }
}
