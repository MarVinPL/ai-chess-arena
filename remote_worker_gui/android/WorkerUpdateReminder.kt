package pl.marvin.aichessarena.worker

import android.app.Activity
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageInstaller
import android.os.Build
import android.os.Bundle
import androidx.core.app.NotificationCompat
import androidx.core.content.pm.PackageInfoCompat

/**
 * Issue #1060, both apps: an update handed to Android stays on the person's list
 * until it is installed. Closing Android's window or swiping the notification
 * away brings the notification back; only installing or the "updates" switch ends
 * it. It only reopens windows: it never installs, and never touches the update
 * journals or the reservation in the Arena.
 */
object WorkerUpdateReminder {
    private const val PREFERENCES = "worker_update_reminder_v1"
    private const val CHANNEL = "worker_update_reminder"
    private const val NOTIFICATION_ID = 9347
    const val ACTION_DISMISSED = "pl.marvin.aichessarena.worker.UPDATE_REMINDER_DISMISSED"

    private fun stored(context: Context) = context.getSharedPreferences(PREFERENCES, Context.MODE_PRIVATE)

    private fun manager(context: Context) =
        context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager

    private fun version(context: Context) =
        PackageInfoCompat.getLongVersionCode(context.packageManager.getPackageInfo(context.packageName, 0))

    /** What Android said about an install session of this app. */
    fun onStatus(context: Context, session: Int, status: Int, confirmation: Intent?) {
        if (status == PackageInstaller.STATUS_PENDING_USER_ACTION) {
            if (confirmation == null) return
            stored(context).edit().putInt("session", session).putLong("version", version(context))
                .putString("confirmation", confirmation.toUri(Intent.URI_INTENT_SCHEME)).commit()
        } else {
            // A late answer about an earlier attempt changes nothing.
            if (stored(context).getInt("session", -1) != session) return
            when (status) {
                PackageInstaller.STATUS_SUCCESS,
                // This file can never be installed over the app, so do not ask for it again.
                PackageInstaller.STATUS_FAILURE_CONFLICT,
                PackageInstaller.STATUS_FAILURE_INCOMPATIBLE -> return finish(context)
                // Android closed the session, so a new attempt starts in the app.
                else -> stored(context).edit().remove("confirmation").commit()
            }
        }
        show(context, true)
    }

    /** Shown only while the app is not on screen; `alert` is false when it merely comes back. */
    fun show(context: Context, alert: Boolean) {
        val stored = stored(context)
        val session = stored.getInt("session", -1)
        if (session < 0) return
        if (version(context) != stored.getLong("version", -1)) return finish(context)
        val manager = manager(context)
        if (WorkerAlerts.onScreen || !WorkerAlerts.updatesEnabled(context) || !manager.areNotificationsEnabled()) return
        // Android's window can be opened again only while its session lives.
        val window = stored.getString("confirmation", null)
            ?.takeIf { context.packageManager.packageInstaller.getSessionInfo(session) != null }
            ?.let { runCatching { Intent.parseUri(it, Intent.URI_INTENT_SCHEME) }.getOrNull() }
        val open = (window ?: Intent(context, WorkerOpenUpdatesActivity::class.java))
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        if (Build.VERSION.SDK_INT >= 26) {
            manager.createNotificationChannel(
                NotificationChannel(CHANNEL, "Niedokończona aktualizacja", NotificationManager.IMPORTANCE_HIGH))
        }
        val dismissed = Intent(ACTION_DISMISSED).setClass(context, WorkerInstallStatusReceiver::class.java)
        val flags = PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        // This one leads to the installation, so it replaces "Aktualizacja jest gotowa".
        WorkerAlerts.clear(context, "updates")
        // No auto-cancel: a tap opens the window, and closing that window must not lose the reminder.
        manager.notify(NOTIFICATION_ID, NotificationCompat.Builder(context, CHANNEL)
            .setSmallIcon(android.R.drawable.stat_sys_download_done)
            .setContentTitle(if (window != null) "Aktualizacja czeka na potwierdzenie" else "Aktualizacja nie została zainstalowana")
            .setContentText(if (window != null) "Dotknij, aby zainstalować nową wersję."
                else "Dotknij, aby otworzyć „Aktualizacje” i spróbować ponownie.")
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setOnlyAlertOnce(true)
            .setSilent(!alert)
            .setContentIntent(PendingIntent.getActivity(context, NOTIFICATION_ID, open, flags))
            .setDeleteIntent(PendingIntent.getBroadcast(context, NOTIFICATION_ID, dismissed, flags))
            .build())
    }

    /** Hides it without forgetting the update, for example while the app is on screen. */
    fun hide(context: Context) = manager(context).cancel(NOTIFICATION_ID)

    /** Nothing is left to remind about. */
    fun finish(context: Context) {
        stored(context).edit().remove("session").remove("version").remove("confirmation").commit()
        hide(context)
    }

    fun requestUpdatesTab(context: Context) {
        stored(context).edit().putBoolean("open_updates", true).commit()
    }

    /** True once after the person tapped the reminder that leads to "Aktualizacje". */
    fun takeUpdatesTab(context: Context): Boolean {
        val wanted = stored(context).getBoolean("open_updates", false)
        if (wanted) stored(context).edit().remove("open_updates").commit()
        return wanted
    }
}

/** Target of the reminder: opens the app at "Aktualizacje". Shows nothing itself. */
class WorkerOpenUpdatesActivity : Activity() {
    override fun onCreate(state: Bundle?) {
        super.onCreate(state)
        WorkerUpdateReminder.requestUpdatesTab(this)
        packageManager.getLaunchIntentForPackage(packageName)?.let {
            startActivity(it.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        }
        finish()
    }
}
