package pl.marvin.aichessarena.worker

import android.Manifest
import android.app.Activity
import android.app.DownloadManager
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.provider.Settings
import androidx.core.app.NotificationManagerCompat
import android.content.pm.PackageManager
import android.os.Build
import androidx.core.app.NotificationCompat
import android.net.Uri
import java.io.File

/**
 * Issue #841 experiment only (copied into the app by build_nord_engine.sh when
 * ARENA_EXPERIMENTAL_NORD=1). Hands the Qwen4 pack downloads to the Android
 * system DownloadManager, which keeps going while the app is in the background,
 * resumes after network drops and shows progress in a notification.
 *
 * Files land in the app's own external files dir (no storage permission). Rust
 * checks every file's SHA-256 before the engine may use it.
 */
object WorkerNordDownloads {
    const val DIR = "nord-pack-r13"

    @JvmStatic
    fun packDir(context: Context): String {
        val base = context.getExternalFilesDir(null) ?: error("Brak pamięci zewnętrznej aplikacji")
        val dir = File(base, DIR)
        dir.mkdirs()
        return dir.absolutePath
    }

    /** Enqueue one file; `fileName` is relative to the pack dir. Returns the download id. */
    @JvmStatic
    fun enqueue(context: Context, url: String, fileName: String, title: String): Long {
        require(url.startsWith("https://huggingface.co/")) { "Niedozwolone źródło" }
        require(!fileName.contains('/') && !fileName.startsWith(".")) { "Niedozwolona nazwa" }
        val request = DownloadManager.Request(Uri.parse(url))
            .setTitle(title)
            .setDescription("Qwen4-35B (eksperyment)")
            .setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE)
            .setAllowedOverMetered(false)
            .setAllowedOverRoaming(false)
            .setDestinationInExternalFilesDir(context, null, "$DIR/$fileName")
            .addRequestHeader("User-Agent", "ai-chess-arena-worker-nord-experiment")
        return manager(context).enqueue(request)
    }

    /** "status,bytesSoFar,totalBytes,reason" for one id, or "missing". */
    @JvmStatic
    fun query(context: Context, id: Long): String {
        manager(context).query(DownloadManager.Query().setFilterById(id)).use { c ->
            if (c == null || !c.moveToFirst()) return "missing"
            val status = c.getInt(c.getColumnIndexOrThrow(DownloadManager.COLUMN_STATUS))
            val soFar = c.getLong(c.getColumnIndexOrThrow(DownloadManager.COLUMN_BYTES_DOWNLOADED_SO_FAR))
            val total = c.getLong(c.getColumnIndexOrThrow(DownloadManager.COLUMN_TOTAL_SIZE_BYTES))
            val reason = c.getInt(c.getColumnIndexOrThrow(DownloadManager.COLUMN_REASON))
            return "$status,$soFar,$total,$reason"
        }
    }

    /** Forget the download record; DownloadManager also deletes an unfinished file. */
    @JvmStatic
    fun remove(context: Context, id: Long): Int = manager(context).remove(id)

    private fun manager(context: Context): DownloadManager =
        context.getSystemService(Context.DOWNLOAD_SERVICE) as DownloadManager

    private const val CHANNEL = "nord_verify"
    private const val NOTIFICATION_ID = 8410

    private fun canNotify(context: Context): Boolean =
        Build.VERSION.SDK_INT < 33 ||
            context.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED

    /** Ask once for the notification permission (Android 13+), when the context is the activity. */
    @JvmStatic
    fun requestNotifications(context: Context) {
        if (canNotify(context)) return
        val activity = context as? Activity ?: return
        activity.runOnUiThread {
            activity.requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), NOTIFICATION_ID)
        }
    }

    /**
     * One notification for the SHA-256 check of the pack. `permille` < 0 = no bar.
     * `ongoing` = check in progress (not dismissable); false = final result.
     */
    @JvmStatic
    fun notifyVerify(context: Context, title: String, text: String, permille: Int, ongoing: Boolean) {
        if (!canNotify(context)) return
        val nm = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        if (Build.VERSION.SDK_INT >= 26) {
            nm.createNotificationChannel(
                NotificationChannel(CHANNEL, "Sprawdzanie modelu Qwen4", NotificationManager.IMPORTANCE_LOW))
        }
        val icon = if (ongoing) android.R.drawable.stat_sys_download else android.R.drawable.stat_sys_download_done
        val builder = NotificationCompat.Builder(context, CHANNEL)
            .setSmallIcon(icon)
            .setContentTitle(title)
            .setContentText(text)
            .setStyle(NotificationCompat.BigTextStyle().bigText(text))
            .setOnlyAlertOnce(true)
            .setOngoing(ongoing)
            .setAutoCancel(!ongoing)
        if (permille >= 0) builder.setProgress(1000, permille.coerceIn(0, 1000), false)
        context.packageManager.getLaunchIntentForPackage(context.packageName)?.let { intent ->
            builder.setContentIntent(PendingIntent.getActivity(context, 0, intent,
                PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT))
        }
        nm.notify(NOTIFICATION_ID, builder.build())
    }

    /** True when this app may show notifications (permission and the user's switch). */
    @JvmStatic
    fun notificationsEnabled(context: Context): Boolean =
        canNotify(context) && NotificationManagerCompat.from(context).areNotificationsEnabled()

    /** Ask for the permission; if the system will not show the prompt, open the app's notification settings. */
    @JvmStatic
    fun openNotificationSettings(context: Context) {
        val activity = context as? Activity
        if (activity != null && Build.VERSION.SDK_INT >= 33 && !canNotify(context) && !asked) {
            asked = true
            requestNotifications(context)
            return
        }
        val intent = Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS)
            .putExtra(Settings.EXTRA_APP_PACKAGE, context.packageName)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        context.startActivity(intent)
    }
    private var asked = false

    @JvmStatic
    fun cancelVerify(context: Context) {
        (context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager).cancel(NOTIFICATION_ID)
    }
}
