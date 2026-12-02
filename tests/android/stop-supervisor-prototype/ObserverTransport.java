package pl.arena.stopprobe;

import android.content.Context;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyProperties;
import android.os.SystemClock;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.security.KeyPairGenerator;
import java.security.KeyStore;
import java.security.PrivateKey;
import java.security.Signature;
import java.security.spec.ECGenParameterSpec;
import java.util.Map;
import java.util.ArrayList;
import java.util.List;
import org.json.JSONArray;
import javax.net.ssl.HttpsURLConnection;
import javax.net.ssl.SSLException;
import org.json.JSONObject;

final class ObserverTransport {
    private static final String ALIAS = "arena-stop-probe-observer-v1";
    private static final String PATH = "/api/remote-stop-observer/v1/stop-observations";
    private static final int TIMEOUT_MS = 4_000;
    private static final int BODY_LIMIT = 1024;
    private static final int ASSIGNMENT_BODY_LIMIT = 8192;

    private final URI destination;
    private final PrivateKey key;
    private final ProofJournal journal;

    ObserverTransport(String origin) throws Exception { this(origin, null); }

    ObserverTransport(String origin, Context durableContext) throws Exception {
        journal = durableContext == null ? null : new ProofJournal(durableContext);
        URI base = URI.create(origin);
        if (!"https".equals(base.getScheme()) || base.getHost() == null
                || base.getRawUserInfo() != null || base.getRawQuery() != null
                || base.getRawFragment() != null
                || !("".equals(base.getRawPath()) || "/".equals(base.getRawPath()))) {
            throw new IllegalArgumentException("STOP observer requires a dedicated HTTPS origin");
        }
        destination = base.resolve(PATH);
        key = (PrivateKey) keyStore().getKey(ALIAS, null);
        if (key == null) {
            throw new IllegalStateException("Provision the sandbox STOP observer key first");
        }
    }

    static synchronized String provisionPublicKey() throws Exception {
        KeyStore store = keyStore();
        if (!store.containsAlias(ALIAS)) {
            KeyPairGenerator generator = KeyPairGenerator.getInstance(
                KeyProperties.KEY_ALGORITHM_EC, "AndroidKeyStore");
            generator.initialize(new KeyGenParameterSpec.Builder(ALIAS, KeyProperties.PURPOSE_SIGN)
                .setAlgorithmParameterSpec(new ECGenParameterSpec("secp256r1"))
                .setDigests(KeyProperties.DIGEST_SHA256).build());
            generator.generateKeyPair();
        }
        return hex(store.getCertificate(ALIAS).getPublicKey().getEncoded());
    }

    private static KeyStore keyStore() throws Exception {
        KeyStore store = KeyStore.getInstance("AndroidKeyStore");
        store.load(null);
        return store;
    }

    static final class Assignment {
        final StopObservation execution;
        final String modelSha256;
        final AssignmentWorkload workload;

        Assignment(StopObservation execution, String modelSha256, AssignmentWorkload workload) {
            this.execution = execution;
            this.modelSha256 = modelSha256;
            this.workload = workload;
        }
    }

    Assignment fetchAssignment(String worker, String instance) throws Exception {
        JSONObject reply = post("assignment", StopObservation.assignmentFields(worker, instance), false);
        if (!instance.equals(reply.getString("instance_id"))) {
            throw new IOException("Assignment belongs to another supervisor instance");
        }
        if ("waiting".equals(reply.getString("state"))) {
            requireState(reply, "waiting", 2);
            return null;
        }
        requireState(reply, "assigned", 6);
        String model = reply.getString("model_sha256");
        if (!StopObservation.DIGEST.matcher(model).matches()) {
            throw new IOException("Malformed assigned model digest");
        }
        JSONObject job = reply.getJSONObject("workload");
        if (job.length() != 6) {
            throw new IOException("Unexpected observer workload fields");
        }
        JSONArray list = job.getJSONArray("legal_moves");
        if (list.length() < 1 || list.length() > 256) {
            throw new IOException("Invalid legal move count");
        }
        List<String> moves = new ArrayList<>();
        for (int i = 0; i < list.length(); i++) {
            Object value = list.get(i);
            if (!(value instanceof String)) {
                throw new IOException("Invalid legal move type");
            }
            moves.add((String) value);
        }
        AssignmentWorkload workload = new AssignmentWorkload(
            exactInt(job, "version"), exactString(job, "variant"), exactString(job, "fen"),
            moves, exactInt(job, "max_tokens"), exactInt(job, "timeout_seconds"));
        return new Assignment(new StopObservation(worker, reply.getString("job_id"),
            reply.getString("lease_sha256"), instance), model, workload);
    }

    private static int exactInt(JSONObject job, String field) throws Exception {
        Object value = job.get(field);
        if (!(value instanceof Integer)) {
            throw new IOException("Invalid workload integer");
        }
        return (Integer) value;
    }

    private static String exactString(JSONObject job, String field) throws Exception {
        Object value = job.get(field);
        if (!(value instanceof String)) {
            throw new IOException("Invalid workload string");
        }
        return (String) value;
    }

    void register(StopObservation execution) throws Exception {
        JSONObject reply = post("started", execution.fields("started", null), false);
        requireState(reply, "registered", 1);
    }

    void registerStopClaim(StopObservation execution) throws Exception {
        JSONObject reply = post("stop_claim", execution.fields("stop_claim", null), false);
        requireState(reply, "registered", 1);
    }

    String poll(StopObservation execution) throws Exception {
        JSONObject reply = post("poll", execution.fields("poll", null), false);
        if ("waiting".equals(reply.getString("state"))) {
            requireState(reply, "waiting", 1);
            return null;
        }
        requireState(reply, "stop_requested", 2);
        String request = reply.getString("request_id");
        if (!StopObservation.ID.matcher(request).matches()) {
            throw new IOException("Malformed STOP request identity");
        }
        return request;
    }

    String reportCompletion(StopObservation execution, String uci) throws Exception {
        Map<String, String> evidence = execution.fields("completed", uci);
        byte[] body = signedBody("completed", evidence);
        if (journal != null) body = journal.persist("completed", evidence, body);
        JSONObject reply = send(body, false, BODY_LIMIT);
        String state = completionReceipt(reply, execution.jobId(), execution.leaseDigest());
        if (journal != null) journal.clear(execution.leaseDigest(), "completed", body);
        return state;
    }

    private static String completionReceipt(JSONObject reply, String job, String lease) throws Exception {
        String state = reply.getString("state");
        if ("stop_proof_recorded".equals(state)) {
            if (reply.length() != 5 || !job.equals(reply.getString("job_id"))
                    || !lease.equals(reply.getString("lease_sha256"))
                    || !StopObservation.ID.matcher(reply.getString("request_id")).matches()
                    || !StopObservation.DIGEST.matcher(reply.getString("checkpoint_sha256")).matches()) {
                throw new IOException("Unexpected completed STOP proof receipt");
            }
            return state; // Durable proof delivery only; not STOP ACK or accepted UCI.
        }
        if (reply.length() != 2 || !job.equals(reply.getString("job_id"))
                || !("received_not_applied".equals(state) || "already_received".equals(state))) {
            throw new IOException("Unexpected supervisor result receipt");
        }
        return state;
    }

    String reportTermination(StopObservation execution, String request) throws Exception {
        Map<String, String> evidence = execution.fields("terminated", request);
        byte[] body = signedBody("terminated", evidence);
        if (journal != null) body = journal.persist("terminated", evidence, body);
        JSONObject reply = send(body, true, BODY_LIMIT);
        String digest = terminationReceipt(reply);
        if (journal != null) journal.clear(execution.leaseDigest(), "terminated", body);
        return digest;
    }

    private static String terminationReceipt(JSONObject reply) throws Exception {
        requireState(reply, "acknowledged", 2);
        String digest = reply.getString("checkpoint_sha256");
        if (!StopObservation.DIGEST.matcher(digest).matches()) {
            throw new IOException("Malformed STOP checkpoint digest");
        }
        return digest;
    }

    private static void requireState(JSONObject reply, String expected, int fields) throws Exception {
        if (reply.length() != fields || !expected.equals(reply.getString("state"))) {
            throw new IOException("Unexpected STOP observer reply");
        }
    }

    // Only replay already signed bytes. No result or STOP proof is minted by
    // reconnecting, process death, an empty queue, or a request from the Worker.
    boolean replay(String worker, String job, String lease) throws Exception {
        if (journal == null) return false;
        for (String event : new String[]{"terminated", "completed"}) {
            byte[] body = journal.read(lease, event);
            if (body == null) continue;
            ProofJournal.identity(body, event, worker, job, lease);
            JSONObject reply = send(body, "terminated".equals(event), BODY_LIMIT);
            if ("terminated".equals(event)) terminationReceipt(reply);
            else completionReceipt(reply, job, lease);
            journal.clear(lease, event, body);
            return true;
        }
        return false;
    }

    private JSONObject post(String event, Map<String, String> evidence,
                            boolean waitForReceipt) throws Exception {
        return send(signedBody(event, evidence), waitForReceipt,
            "assignment".equals(event) ? ASSIGNMENT_BODY_LIMIT : BODY_LIMIT);
    }

    private byte[] signedBody(String event, Map<String, String> evidence) throws Exception {
        Signature signer = Signature.getInstance("SHA256withECDSA");
        signer.initSign(key);
        signer.update(StopObservation.signedBytes(event, evidence));
        JSONObject envelope = new JSONObject()
            .put("event", event)
            .put("evidence", new JSONObject(evidence))
            .put("signature", hex(signer.sign()));
        return envelope.toString().getBytes(StandardCharsets.UTF_8);
    }

    private JSONObject send(byte[] body, boolean waitForReceipt, int bodyLimit) throws Exception {
        long deadline = SystemClock.elapsedRealtime() + (waitForReceipt ? 45_000 : 10_000);
        while (true) {
            try {
                return exchange(body, waitForReceipt, bodyLimit);
            } catch (SSLException | RejectedObservation e) {
                throw e;
            } catch (IOException e) {
                if (SystemClock.elapsedRealtime() >= deadline) {
                    throw e;
                }
                Thread.sleep(1000);
            }
        }
    }

    private JSONObject exchange(byte[] body, boolean waitForReceipt, int bodyLimit) throws Exception {
        HttpsURLConnection connection = (HttpsURLConnection) destination.toURL().openConnection();
        try {
            connection.setInstanceFollowRedirects(false);
            connection.setConnectTimeout(TIMEOUT_MS);
            connection.setReadTimeout(TIMEOUT_MS);
            connection.setRequestMethod("POST");
            connection.setDoOutput(true);
            connection.setRequestProperty("Content-Type", "application/json");
            connection.setFixedLengthStreamingMode(body.length);
            try (OutputStream out = connection.getOutputStream()) {
                out.write(body);
            }
            int code = connection.getResponseCode();
            if ((waitForReceipt && code == 202) || code == 429 || code >= 500) {
                throw new IOException("STOP observer retryable response " + code);
            }
            if (code != 200) {
                throw new RejectedObservation("STOP observer HTTP " + code);
            }
            try (InputStream in = connection.getInputStream()) {
                ByteArrayOutputStream response = new ByteArrayOutputStream();
                byte[] buffer = new byte[256];
                int read;
                while ((read = in.read(buffer)) != -1) {
                    if (response.size() + read > bodyLimit) {
                        throw new RejectedObservation("STOP observer response too large");
                    }
                    response.write(buffer, 0, read);
                }
                return new JSONObject(new String(response.toByteArray(), StandardCharsets.UTF_8));
            }
        } finally {
            connection.disconnect();
        }
    }

    private static String hex(byte[] bytes) {
        char[] result = new char[bytes.length * 2];
        String digits = "0123456789abcdef";
        for (int i = 0; i < bytes.length; i++) {
            result[i * 2] = digits.charAt((bytes[i] & 0xff) >>> 4);
            result[i * 2 + 1] = digits.charAt(bytes[i] & 0x0f);
        }
        return new String(result);
    }

    private static final class RejectedObservation extends IOException {
        private static final long serialVersionUID = 1L;

        RejectedObservation(String message) {
            super(message);
        }
    }
}
