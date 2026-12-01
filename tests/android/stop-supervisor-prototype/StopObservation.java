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

    Map<String, String> fields(String event, String request) {
        Map<String, String> fields = new TreeMap<>();
        fields.put("worker_id", worker);
        fields.put("job_id", job);
        fields.put("lease_sha256", lease);
        fields.put("instance_id", instance);
        if ("terminated".equals(event)) {
            fields.put("request_id", require(ID, request));
        } else if (request != null || !("started".equals(event) || "poll".equals(event))) {
            throw new IllegalArgumentException("Invalid STOP observation");
        }
        return fields;
    }

    byte[] signedBytes(String event, String request) {
        Map<String, String> fields = fields(event, request);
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
