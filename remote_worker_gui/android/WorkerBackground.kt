package pl.marvin.aichessarena.worker

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.ComponentName
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.net.Uri
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.PowerManager
import android.provider.Settings
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat

/**
 * Both apps (copied by inject_background.py): the person's "Działaj w tle" switch. While on, a foreground service with a
 * visible notification keeps the process alive, so the page keeps collecting
 * panel commands. Updates always ask in Android's own window.
 */
object WorkerBackground {
    private const val PREFERENCES = "worker_background_v1"
    private const val CHANNEL = "background_work"
    const val NOTIFICATION_ID = 9341
    const val UPDATED_ID = 9342

    @JvmStatic
    fun isEnabled(context: Context): Boolean =
        context.getSharedPreferences(PREFERENCES, Context.MODE_PRIVATE).getBoolean("enabled", false)

    /** #1039: only with the service running may native code work for a sleeping page. */
    @JvmStatic
    fun isRunning(): Boolean = WorkerPush.handledInBackground

    /** Stores the switch and starts or stops the service; call while the app is visible. */
    @JvmStatic
    fun setEnabled(context: Context, on: Boolean): Boolean {
        val was = isEnabled(context)
        context.getSharedPreferences(PREFERENCES, Context.MODE_PRIVATE).edit()
            .putBoolean("enabled", on).remove("resume").commit()
        val service = Intent(context, WorkerBackgroundService::class.java)
        if (on) {
            WorkerPush.requestNotifications(context)
            ContextCompat.startForegroundService(context, service)
            // Only when the person switches it on, never at a later app start.
            if (!was && !Settings.canDrawOverlays(context)) openOverlaySettings(context)
        } else {
            context.stopService(service)
        }
        return on
    }

    /**
     * Switches the service off while an update installs (Android's installer window failed with it on)
     * and remembers that the new version should reopen; the page switches it on again.
     */
    @JvmStatic
    fun suspendForUpdate(context: Context): Boolean {
        if (!isEnabled(context)) return false
        context.getSharedPreferences(PREFERENCES, Context.MODE_PRIVATE).edit()
            .putBoolean("enabled", false).putBoolean("resume", true).commit()
        context.stopService(Intent(context, WorkerBackgroundService::class.java))
        return true
    }

    /**
     * #1022: what the Worker is doing now, in the service's own notification. Runs on the main
     * thread like the service callbacks, so a late text cannot bring back a stopped notification.
     */
    @JvmStatic
    fun showStatus(context: Context, title: String, text: String): Boolean {
        if (!WorkerPush.handledInBackground) return false
        val app = context.applicationContext
        Handler(Looper.getMainLooper()).post {
            if (WorkerPush.handledInBackground) runCatching {
                (app.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager)
                    .notify(NOTIFICATION_ID, notification(app, title, text, stopIntent(app)))
            }
        }
        return true
    }

    internal fun stopIntent(context: Context): PendingIntent = PendingIntent.getService(context, 1,
        Intent(context, WorkerBackgroundService::class.java).setAction(WorkerBackgroundService.ACTION_STOP),
        PendingIntent.FLAG_IMMUTABLE)

    fun reopenAfterUpdate(context: Context): Boolean =
        isEnabled(context) || context.getSharedPreferences(PREFERENCES, Context.MODE_PRIVATE).getBoolean("resume", false)

    /**
     * #1039: in Doze only an app exempt from battery optimization surely keeps its network and its
     * processor lock. Android asks the person; HyperOS has one more limit of its own in its settings.
     */
    @JvmStatic
    fun batteryUnrestricted(context: Context, ask: Boolean): Boolean {
        val power = context.getSystemService(Context.POWER_SERVICE) as PowerManager
        if (power.isIgnoringBatteryOptimizations(context.packageName)) return true
        if (ask) {
            context.startActivity(Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                Uri.parse("package:${context.packageName}")).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        }
        return false
    }

    /** HyperOS/MIUI "Autostart" list; no app can switch it, only show it. Elsewhere the app's own page. */
    @JvmStatic
    fun openAutostart(context: Context) {
        val miui = Intent().setComponent(ComponentName("com.miui.securitycenter",
            "com.miui.permcenter.autostart.AutoStartManagementActivity")).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        if (runCatching { context.startActivity(miui) }.isSuccess) return
        context.startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
            Uri.parse("package:${context.packageName}")).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
    }

    /** "Display over other apps": with it Android lets the app open itself from the background. */
    private fun openOverlaySettings(context: Context) {
        runCatching {
            context.startActivity(Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION,
                Uri.parse("package:${context.packageName}")).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        }
    }

    fun notification(context: Context, title: String, text: String, stop: PendingIntent?): Notification {
        val manager = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        if (Build.VERSION.SDK_INT >= 26) {
            manager.createNotificationChannel(
                NotificationChannel(CHANNEL, "Praca w tle", NotificationManager.IMPORTANCE_LOW))
        }
        val builder = NotificationCompat.Builder(context, CHANNEL)
            .setSmallIcon(android.R.drawable.stat_notify_sync)
            .setContentTitle(title)
            .setContentText(text)
            .setStyle(NotificationCompat.BigTextStyle().bigText(text))
            .setOnlyAlertOnce(true)
        context.packageManager.getLaunchIntentForPackage(context.packageName)?.let {
            builder.setContentIntent(PendingIntent.getActivity(context, NOTIFICATION_ID, it,
                PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT))
        }
        if (stop != null) builder.addAction(0, "Wyłącz", stop)
        return builder.build()
    }

    /** Android closes the app to update it; reopen it where the person allowed that. */
    fun reopen(context: Context) {
        // The notification stays in case the system (for example HyperOS) blocks the start.
        showUpdated(context)
        if (!Settings.canDrawOverlays(context)) return
        val open = context.packageManager.getLaunchIntentForPackage(context.packageName) ?: return
        runCatching { context.startActivity(open.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }
    }

    private fun showUpdated(context: Context) {
        val manager = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        runCatching {
            manager.notify(UPDATED_ID, notification(context, "Worker zaktualizowany",
                "Dotknij, aby dalej pracował w tle.", null))
        }
    }
}

class WorkerBackgroundService : Service() {
    private var wake: PowerManager.WakeLock? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val shown = WorkerBackground.notification(this, "Worker pracuje w tle",
            "Odbiera polecenia z panelu Areny.", WorkerBackground.stopIntent(this))
        if (Build.VERSION.SDK_INT >= 34) {
            startForeground(WorkerBackground.NOTIFICATION_ID, shown, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE)
        } else {
            startForeground(WorkerBackground.NOTIFICATION_ID, shown)
        }
        if (intent?.action == ACTION_STOP) {
            WorkerBackground.setEnabled(this, false)
            return START_NOT_STICKY
        }
        WorkerPush.handledInBackground = true
        (getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager)
            .cancel(WorkerBackground.UPDATED_ID)
        if (wake == null) {
            wake = (getSystemService(Context.POWER_SERVICE) as PowerManager)
                .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "arena:worker-background").apply { acquire() }
        }
        WorkerSleepDiary.start(this)
        // A restarted process has no app page, so there is nothing to keep alive.
        return START_NOT_STICKY
    }

    /**
     * Swiped away from recent apps: the page is gone, so stop claiming to listen and say so.
     * Some systems (possibly HyperOS) kill the app without this call; then nothing can be shown.
     */
    override fun onTaskRemoved(rootIntent: Intent?) {
        WorkerPush.handledInBackground = false
        runCatching { WorkerAlerts.showClosed(this) }
        stopSelf()
    }

    override fun onDestroy() {
        WorkerPush.handledInBackground = false
        WorkerSleepDiary.stop(this)
        wake?.let { if (it.isHeld) it.release() }
        wake = null
        super.onDestroy()
    }

    companion object {
        internal const val ACTION_STOP = "pl.marvin.aichessarena.worker.BACKGROUND_STOP"
    }
}

class WorkerUpdatedReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action != Intent.ACTION_MY_PACKAGE_REPLACED) return
        WorkerUpdateReminder.finish(context)
        if (WorkerBackground.reopenAfterUpdate(context)) WorkerBackground.reopen(context)
    }
}
