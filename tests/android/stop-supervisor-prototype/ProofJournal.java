package pl.arena.stopprobe;

import android.content.Context;
import android.system.Os;
import android.system.OsConstants;
import android.util.AtomicFile;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileDescriptor;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.Map;
import org.json.JSONObject;

final class ProofJournal {
    private final File root;
    ProofJournal(Context context) { root = context.getApplicationContext().getNoBackupFilesDir(); }

    private AtomicFile file(String lease, String event) {
        if (!StopObservation.DIGEST.matcher(lease).matches()
                || !("terminated".equals(event) || "completed".equals(event))) {
            throw new IllegalArgumentException("Invalid proof identity");
        }
        return new AtomicFile(new File(root, "stop-proof-" + lease + "-" + event + ".json"));
    }

    private void syncRoot() throws Exception {
        FileDescriptor fd = Os.open(root.getAbsolutePath(), OsConstants.O_RDONLY, 0);
        try { Os.fsync(fd); } finally { Os.close(fd); }
    }

    private static boolean exists(AtomicFile file) {
        File base = file.getBaseFile();
        return base.exists() || new File(base.getPath() + ".bak").exists()
            || new File(base.getPath() + ".new").exists();
    }

    synchronized byte[] read(String lease, String event) throws Exception {
        AtomicFile file = file(lease, event);
        if (!exists(file)) return null;
        try (FileInputStream input = file.openRead()) {
            ByteArrayOutputStream bytes = new ByteArrayOutputStream();
            byte[] buffer = new byte[256];
            int count;
            while ((count = input.read(buffer)) != -1) {
                if (bytes.size() + count > 2048) throw new IOException("Oversized proof journal");
                bytes.write(buffer, 0, count);
            }
            if (bytes.size() == 0) throw new IOException("Empty proof journal");
            return bytes.toByteArray();
        }
    }

    static JSONObject identity(byte[] bytes, String event, String worker, String job, String lease) throws Exception {
        JSONObject envelope = new JSONObject(new String(bytes, StandardCharsets.UTF_8));
        JSONObject evidence = envelope.getJSONObject("evidence");
        if (envelope.length() != 3 || !event.equals(envelope.getString("event"))
                || !worker.equals(evidence.getString("worker_id"))
                || !job.equals(evidence.getString("job_id")) || !lease.equals(evidence.getString("lease_sha256"))
                || evidence.length() != 5 || !StopObservation.ID.matcher(evidence.getString("instance_id")).matches()
                || !envelope.getString("signature").matches("[a-f0-9]{16,144}")) {
            throw new IOException("Mismatched proof journal");
        }
        return evidence;
    }

    synchronized byte[] persist(String event, Map<String, String> evidence, byte[] signed) throws Exception {
        String lease = evidence.get("lease_sha256");
        AtomicFile file = file(lease, event);
        byte[] existing = read(lease, event);
        if (existing != null) {
            JSONObject recorded = identity(existing, event, evidence.get("worker_id"), evidence.get("job_id"), lease);
            for (Map.Entry<String, String> entry : evidence.entrySet()) {
                if (!entry.getValue().equals(recorded.getString(entry.getKey()))) throw new IOException("Proof conflict");
            }
            return existing;
        }
        FileOutputStream out = file.startWrite();
        try { out.write(signed); out.getFD().sync(); file.finishWrite(out); }
        catch (Exception failed) { file.failWrite(out); throw failed; }
        syncRoot();
        if (!MessageDigest.isEqual(signed, read(lease, event))) throw new IOException("Proof not durable");
        return signed;
    }

    synchronized void clear(String lease, String event, byte[] expected) throws Exception {
        byte[] actual = read(lease, event);
        if (actual == null || !MessageDigest.isEqual(actual, expected)) throw new IOException("Proof changed");
        AtomicFile file = file(lease, event);
        file.delete();
        syncRoot();
        if (exists(file)) throw new IOException("Proof deletion failed");
    }
}
