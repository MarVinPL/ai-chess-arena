package pl.arena.stopprotocol;

import android.content.Context;
import android.content.pm.ApplicationInfo;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.content.pm.Signature;
import android.os.Process;
import java.security.MessageDigest;

/** The package name is routing only. The exact current certificate and UID are trust. */
public final class StopPeer {
    public static final String WORKER = "pl.marvin.aichessarena.worker";
    public static final String SUPERVISOR = "pl.arena.stopsupervisor";
    public static final String SERVICE = "pl.arena.stopprobe.SupervisorIngressService";
    public static final String INTERFACE = "pl.arena.stopprotocol.Handoff.v1";
    public static final int HANDOFF = android.os.IBinder.FIRST_CALL_TRANSACTION;
    public static final int RECOVER = HANDOFF + 1;

    private StopPeer() { }

    @SuppressWarnings("deprecation")
    public static int verify(Context context, String name, String pin) throws Exception {
        if (pin == null || !pin.matches("[a-f0-9]{64}")) throw new SecurityException("Peer not provisioned");
        PackageManager pm = context.getPackageManager();
        PackageInfo info = pm.getPackageInfo(name, PackageManager.GET_SIGNING_CERTIFICATES);
        if (!name.equals(info.packageName) || info.applicationInfo == null || info.signingInfo == null
                || (info.applicationInfo.flags & ApplicationInfo.FLAG_DEBUGGABLE) != 0
                || info.signingInfo.hasMultipleSigners()) throw new SecurityException("Untrusted package");
        Signature[] signers = info.signingInfo.getApkContentsSigners();
        if (signers == null || signers.length != 1) throw new SecurityException("Ambiguous signer");
        byte[] expected = decode(pin);
        byte[] actual = MessageDigest.getInstance("SHA-256").digest(signers[0].toByteArray());
        if (!MessageDigest.isEqual(expected, actual)) throw new SecurityException("Wrong peer certificate");
        int uid = info.applicationInfo.uid;
        String[] packages = pm.getPackagesForUid(uid);
        if (uid == Process.myUid() || packages == null || packages.length != 1 || !name.equals(packages[0])) {
            throw new SecurityException("Peer must have its own UID");
        }
        return uid;
    }

    public static byte[] decode(String digest) {
        if (digest == null || !digest.matches("[a-f0-9]{64}")) throw new IllegalArgumentException("Invalid digest");
        byte[] bytes = new byte[32];
        for (int i = 0; i < bytes.length; i++) bytes[i] = (byte) Integer.parseInt(digest.substring(i*2, i*2+2), 16);
        return bytes;
    }
}
