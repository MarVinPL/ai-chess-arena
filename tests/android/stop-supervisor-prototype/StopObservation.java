package pl.arena.stopprobe;

import java.nio.charset.StandardCharsets;
import java.util.Map;
import java.util.TreeMap;
import java.util.regex.Pattern;

final class StopObservation {
    private static final Pattern IDENT = Pattern.compile("[A-Za-z0-9_-]{8,96}");
    static final Pattern ID = Pattern.compile("[0-9a-f]{32}");
    static final Pattern DIGEST = Pattern.compile("[0-9a-f]{64}");
    private static final String DOMAIN = "arena-native-stop-observer-v1\0";

    private final String worker;
    private final String job;
    private final String lease;
    private final String instance;

    StopObservation(String worker, String job, String lease, String instance) {
        this.worker = require(IDENT, worker);
        this.job = require(IDENT, job);
        this.lease = require(DIGEST, lease);
        this.instance = require(ID, instance);
    }

    String jobId() { return job; }
    String leaseDigest() { return lease; }

    Map<String, String> fields(String event, String request) {
        Map<String, String> fields = new TreeMap<>();
        fields.put("worker_id", worker);
        fields.put("job_id", job);
        fields.put("lease_sha256", lease);
        fields.put("instance_id", instance);
        if ("terminated".equals(event)) {
            fields.put("request_id", require(ID, request));
        } else if ("completed".equals(event)) {
            fields.put("uci", require(Pattern.compile("[a-h][1-8][a-h][1-8][qrbn]?"), request));
        } else if (request != null || !("started".equals(event) || "stop_claim".equals(event) || "poll".equals(event))) {
            throw new IllegalArgumentException("Invalid STOP observation");
        }
        return fields;
    }

    static Map<String, String> assignmentFields(String worker, String instance) {
        return Map.of("worker_id", require(IDENT, worker), "instance_id", require(ID, instance));
    }

    static byte[] signedBytes(String event, Map<String, String> evidence) {
        Map<String, String> fields = new TreeMap<>(evidence);
        fields.put("event", event);
        StringBuilder json = new StringBuilder(DOMAIN).append('{');
        String delimiter = "";
        // Validated values consist solely of ASCII letters, digits, underscore and hyphen.
        for (Map.Entry<String, String> field : fields.entrySet()) {
            json.append(delimiter).append('"').append(field.getKey()).append("\":\"")
                .append(field.getValue()).append('"');
            delimiter = ",";
        }
        return json.append('}').toString().getBytes(StandardCharsets.US_ASCII);
    }

    private static String require(Pattern pattern, String value) {
        if (value == null || !pattern.matcher(value).matches()) {
            throw new IllegalArgumentException("Invalid STOP observation identity");
        }
        return value;
    }
}
