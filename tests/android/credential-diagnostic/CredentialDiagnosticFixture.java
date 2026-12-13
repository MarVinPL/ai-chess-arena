import android.content.Context;
import android.content.SharedPreferences;
import pl.marvin.aichessarena.worker.WorkerCredentialVault;
import java.io.InputStream;
import java.io.OutputStream;
import java.lang.reflect.Field;
import java.nio.charset.StandardCharsets;
import java.security.*;
import java.security.cert.Certificate;
import java.util.Date;
import java.util.Enumeration;
import javax.crypto.Cipher;
import javax.crypto.spec.GCMParameterSpec;
import javax.crypto.spec.SecretKeySpec;

// Synthetic data and a JVM-only provider; no Android runtime or actual vault.
public final class CredentialDiagnosticFixture {
    private static final SecretKeySpec FIXTURE_KEY = new SecretKeySpec(new byte[32], "AES");
    private static int cases, prefsReads, keyReads;
    private static Object value;
    private static boolean present, keyFailure;
    private static Key fakeKey = FIXTURE_KEY;

    public static final class FakeStore extends KeyStoreSpi {
        @Override public Key engineGetKey(String alias, char[] password) throws UnrecoverableKeyException {
            keyReads++;
            if (keyFailure) throw new UnrecoverableKeyException("SYNTHETIC_CANARY");
            return fakeKey;
        }
        @Override public void engineLoad(InputStream in, char[] password) {}
        @Override public Certificate[] engineGetCertificateChain(String alias) { throw unexpected(); }
        @Override public Certificate engineGetCertificate(String alias) { throw unexpected(); }
        @Override public Date engineGetCreationDate(String alias) { throw unexpected(); }
        @Override public void engineSetKeyEntry(String alias, Key key, char[] password, Certificate[] chain) { throw unexpected(); }
        @Override public void engineSetKeyEntry(String alias, byte[] key, Certificate[] chain) { throw unexpected(); }
        @Override public void engineSetCertificateEntry(String alias, Certificate cert) { throw unexpected(); }
        @Override public void engineDeleteEntry(String alias) { throw unexpected(); }
        @Override public Enumeration<String> engineAliases() { throw unexpected(); }
        @Override public boolean engineContainsAlias(String alias) { throw unexpected(); }
        @Override public int engineSize() { throw unexpected(); }
        @Override public boolean engineIsKeyEntry(String alias) { throw unexpected(); }
        @Override public boolean engineIsCertificateEntry(String alias) { throw unexpected(); }
        @Override public String engineGetCertificateAlias(Certificate cert) { throw unexpected(); }
        @Override public void engineStore(OutputStream out, char[] password) { throw unexpected(); }
    }
    private static AssertionError unexpected() { return new AssertionError("unexpected additional probe or mutation"); }
    private static final Context CONTEXT = new Context() {
        @Override public SharedPreferences getSharedPreferences(String name, int mode) {
            prefsReads++;
            return new SharedPreferences() {
                @Override public boolean contains(String name) { return present; }
                @Override public String getString(String name, String fallback) { return (String) value; }
                @Override public Editor edit() { throw unexpected(); }
            };
        }
    };
    private static void expect(boolean condition, String check) {
        if (!condition) throw new AssertionError(check);
    }
    private static void expectRead(String label, boolean hasRecord, Object input, int code, int keyAccesses) {
        present = hasRecord; value = input; prefsReads = keyReads = 0;
        try {
            WorkerCredentialVault.load(CONTEXT);
            throw new AssertionError(label + ": must fail");
        } catch (Exception failure) {
            expect(WorkerCredentialVault.diagnosticReadFailure(failure) == code, label + ": wrong failure code");
        }
        expect(prefsReads == 1, label + ": repeated prefs read");
        expect(keyReads == keyAccesses, label + ": repeated key access");
        expect(value == input, label + ": storage mutated");
        cases++;
    }
    private static String envelope(String raw, boolean tamper) throws Exception {
        byte[] iv = new byte[12];
        Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(Cipher.ENCRYPT_MODE, FIXTURE_KEY, new GCMParameterSpec(128, iv));
        byte[] ciphertext = cipher.doFinal(raw.getBytes(StandardCharsets.US_ASCII));
        byte[] encoded = new byte[13 + ciphertext.length];
        encoded[0] = 1;
        System.arraycopy(iv, 0, encoded, 1, 12);
        System.arraycopy(ciphertext, 0, encoded, 13, ciphertext.length);
        if (tamper) encoded[encoded.length - 1] ^= 1;
        return java.util.Base64.getEncoder().encodeToString(encoded);
    }
    public static void main(String[] args) throws Exception {
        Provider provider = new Provider("SyntheticArena465", "1.0", "synthetic fixture only") {};
        provider.put("KeyStore.AndroidKeyStore", FakeStore.class.getName());
        Security.addProvider(provider);
        present = false; prefsReads = keyReads = 0;
        expect(WorkerCredentialVault.load(CONTEXT) == null, "legacy absence mapping");
        expect(prefsReads == 1 && keyReads == 0, "absence must not probe key");
        cases++;
        expectRead("wrong preference type", true, 7, 2, 0);
        expectRead("contains but null", true, null, 0, 0);
        expectRead("invalid Base64", true, "%%%", 2, 0);
        expectRead("oversize", true, "A".repeat(1500), 2, 0);
        expectRead("short envelope", true, "AA==", 2, 0);
        expectRead("unknown format", true, java.util.Base64.getEncoder().encodeToString(new byte[40]), 2, 0);
        String synthetic = "x".repeat(43), good = envelope(synthetic, false);
        present = true; value = good; prefsReads = keyReads = 0;
        expect(synthetic.equals(WorkerCredentialVault.load(CONTEXT)), "existing read unchanged");
        expect(prefsReads == 1 && keyReads == 1 && value == good, "one read and no mutation");
        cases++;
        expectRead("tag mismatch", true, envelope(synthetic, true), 5, 1);
        expectRead("bad plaintext", true, envelope("bad\nrecord", false), 3, 1);
        fakeKey = null;
        expectRead("ambiguous missing key", true, good, 0, 1);
        fakeKey = new Key() {
            public String getAlgorithm() { return "fixture"; }
            public String getFormat() { return "fixture"; }
            public byte[] getEncoded() { return new byte[0]; }
        };
        expectRead("wrong key type", true, good, 4, 1);
        fakeKey = FIXTURE_KEY; keyFailure = true;
        expectRead("key access failure", true, good, 4, 1);
        keyFailure = false;
        // Fixture-only injection of existing process-local latch.
        Field latch = WorkerCredentialVault.class.getDeclaredField("uncertain");
        latch.setAccessible(true); latch.setBoolean(null, true);
        prefsReads = keyReads = 0;
        try {
            WorkerCredentialVault.load(CONTEXT);
            throw new AssertionError("uncertain must deny");
        } catch (Exception failure) {
            expect(WorkerCredentialVault.diagnosticReadFailure(failure) == 1, "shared latch code");
        }
        expect(prefsReads == 0 && keyReads == 0, "uncertain must not read");
        latch.setBoolean(null, false);
        cases++;
        for (String message : new String[] {"Android Keystore key missing", "Corrupted token envelope", "SYNTHETIC_CANARY"}) {
            expect(WorkerCredentialVault.diagnosticReadFailure(new IllegalStateException(message)) == 0, "no text-based classification");
            cases++;
        }
        System.out.println("Kotlin synthetic JVM fixture: " + cases + " cases PASS");
    }
}
