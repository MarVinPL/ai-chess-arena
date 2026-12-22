package pl.marvin.aichessarena.worker

import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageInfo
import android.content.pm.PackageInstaller
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.provider.Settings
import java.io.File
import java.security.MessageDigest

/**
 * Issue #887, Qwen4 test app only (copied by build_nord_engine.sh when
 * ARENA_TEST_APP_UPDATES=1): Android side of updates from the private test
 * index. Rust decides what may be installed; Android asks the person.
 */
object WorkerTestUpdate {
    private const val INDEX_ASSET = "qwen4-test-index.json"

    /** The JSON added while signing; it holds the private index address. */
    @JvmStatic
    fun indexAsset(context: Context): String =
        context.assets.open(INDEX_ASSET).bufferedReader().use { it.readText() }

    /** "package,versionCode,certificateSha256" of this app (empty path) or of an APK file. */
    @JvmStatic
    fun identity(context: Context, apk: String): String {
        val pm = context.packageManager
        val flags = PackageManager.GET_SIGNING_CERTIFICATES
        @Suppress("DEPRECATION")
        val info: PackageInfo = if (apk.isEmpty()) pm.getPackageInfo(context.packageName, flags)
            else pm.getPackageArchiveInfo(apk, flags) ?: error("Nieczytelny APK")
        val signing = info.signingInfo ?: error("Brak podpisu")
        check(!signing.hasMultipleSigners()) { "Wiele podpisów" }
        val certificate = signing.apkContentsSigners.single().toByteArray()
        val sha = MessageDigest.getInstance("SHA-256").digest(certificate).joinToString("") { "%02x".format(it) }
        return "${info.packageName},${info.longVersionCode},$sha"
    }

    @JvmStatic
    fun canInstall(context: Context): Boolean = context.packageManager.canRequestPackageInstalls()

    /** Android's own switch "install unknown apps" for this app. */
    @JvmStatic
    fun openInstallPermission(context: Context) {
        context.startActivity(Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:${context.packageName}"))
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
    }

    /** Hands the verified APK to Android and returns the session id; the person confirms in Android's window. */
    @JvmStatic
    fun install(context: Context, apk: String): Int {
        val file = File(apk)
        val installer = context.packageManager.packageInstaller
        installer.mySessions.forEach { runCatching { installer.abandonSession(it.sessionId) } }
        val params = PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL)
        params.setAppPackageName(context.packageName)
        params.setSize(file.length())
        // With "Działaj w tle" on, ask Android to update without its window; it may still ask.
        if (Build.VERSION.SDK_INT >= 31 && WorkerBackground.isEnabled(context)) {
            params.setRequireUserAction(PackageInstaller.SessionParams.USER_ACTION_NOT_REQUIRED)
        }
        val id = installer.createSession(params)
        try {
            installer.openSession(id).use { session ->
                session.openWrite("base.apk", 0, file.length()).use { out ->
                    file.inputStream().use { it.copyTo(out, 1 shl 20) }
                    session.fsync(out)
                }
                val status = Intent(WorkerInstallStatusReceiver.ACTION_INSTALL_STATUS)
                    .setClass(context, WorkerInstallStatusReceiver::class.java)
                // Mutable: PackageInstaller adds the status extras. The component is explicit.
                val pending = PendingIntent.getBroadcast(context, id, status,
                    PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_MUTABLE)
                session.commit(pending.intentSender)
            }
        } catch (error: Exception) {
            runCatching { installer.abandonSession(id) }
            throw error
        }
        return id
    }
}
