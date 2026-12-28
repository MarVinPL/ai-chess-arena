package pl.marvin.aichessarena.worker

import android.Manifest
import android.app.Activity
import android.app.Application
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import androidx.core.app.NotificationCompat
import com.google.android.gms.tasks.Tasks
import com.google.firebase.FirebaseApp
import com.google.firebase.FirebaseOptions
import com.google.firebase.messaging.FirebaseMessaging
import com.google.firebase.messaging.FirebaseMessagingService
import com.google.firebase.messaging.RemoteMessage
import java.util.concurrent.TimeUnit

/**
 * Wake-up for a command queued in the panel (#934). The push carries no command:
 * it shows a notification, and only opening the app collects the command.
 *
 * The Firebase client identifiers come from the Arena after the person allows
 * control from the panel, so nothing contacts Firebase before that.
 */
object WorkerPush {
    private const val PREFERENCES = "worker_push_config_v1"
    private const val CHANNEL = "panel_commands"
    private const val NOTIFICATION_ID = 9340
    private const val COMMAND_LIFETIME_MS = 600_000L
    private const val TOKEN_TIMEOUT_SECONDS = 30L
    private val KEYS = arrayOf("project_id", "app_id", "api_key", "sender_id")

    @Volatile private var onScreen = false
    /** Set while the background service runs: the page collects commands by itself. */
    @Volatile var handledInBackground = false
    private const val CONFIRM_ID = 9343
    private var watching = false

    @JvmStatic
    fun packageName(context: Context): String = context.packageName

    /** Blocking; call off the main thread. The push token, or "!" and why there is none. */
    @JvmStatic
    fun token(context: Context, projectId: String, appId: String, apiKey: String, senderId: String): String =
        try {
            fetchToken(context, projectId, appId, apiKey, senderId)
        } catch (error: Throwable) {
            val cause = error.cause ?: error
            "!" + (cause.message ?: cause.javaClass.simpleName).take(160)
        }

    private fun fetchToken(context: Context, projectId: String, appId: String, apiKey: String, senderId: String): String {
        val values = arrayOf(projectId, appId, apiKey, senderId)
        val stored = context.getSharedPreferences(PREFERENCES, Context.MODE_PRIVATE)
        if (KEYS.indices.any { stored.getString(KEYS[it], null) != values[it] }) {
            val edit = stored.edit()
            KEYS.indices.forEach { edit.putString(KEYS[it], values[it]) }
            edit.commit()
            FirebaseApp.getApps(context).forEach { it.delete() }
        }
        check(initialize(context)) { "Firebase" }
        watchScreen(context)
        return Tasks.await(FirebaseMessaging.getInstance().token, TOKEN_TIMEOUT_SECONDS, TimeUnit.SECONDS)
    }

    /** Android 13+ asks for notifications; called only when the person switches control on. */
    @JvmStatic
    fun requestNotifications(context: Context) {
        val activity = context as? Activity ?: return
        if (canNotify(context)) return
        activity.runOnUiThread {
            activity.requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), NOTIFICATION_ID)
        }
    }

    /** A push may start the process without the app, so the stored identifiers are used. */
    @Synchronized
    fun initialize(context: Context): Boolean {
        if (FirebaseApp.getApps(context).isNotEmpty()) return true
        val stored = context.getSharedPreferences(PREFERENCES, Context.MODE_PRIVATE)
        val (projectId, appId, apiKey, senderId) = KEYS.map { stored.getString(it, null) ?: return false }
        FirebaseApp.initializeApp(context.applicationContext, FirebaseOptions.Builder()
            .setProjectId(projectId).setApplicationId(appId).setApiKey(apiKey).setGcmSenderId(senderId).build())
        return true
    }

    fun show(context: Context) {
        // On screen the app collects the command by itself within seconds.
        if (onScreen || handledInBackground || !canNotify(context)) return
        val manager = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        if (Build.VERSION.SDK_INT >= 26) {
            manager.createNotificationChannel(
                NotificationChannel(CHANNEL, "Polecenia z panelu Areny", NotificationManager.IMPORTANCE_HIGH))
        }
        val open = context.packageManager.getLaunchIntentForPackage(context.packageName) ?: return
        manager.notify(NOTIFICATION_ID, NotificationCompat.Builder(context, CHANNEL)
            .setSmallIcon(android.R.drawable.stat_notify_sync)
            .setContentTitle("Polecenie z panelu Areny")
            .setContentText("Dotknij, aby otworzyć Workera i je wykonać.")
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setAutoCancel(true)
            .setTimeoutAfter(COMMAND_LIFETIME_MS)
            .setContentIntent(PendingIntent.getActivity(context, NOTIFICATION_ID, open,
                PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT))
            .build())
    }

    /** Android blocks opening its install window from the background: offer it as a notification. */
    fun offerInstallConfirmation(context: Context, confirmation: Intent) {
        if (!watching || onScreen || !canNotify(context)) return
        val manager = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        if (Build.VERSION.SDK_INT >= 26) {
            manager.createNotificationChannel(
                NotificationChannel(CHANNEL, "Polecenia z panelu Areny", NotificationManager.IMPORTANCE_HIGH))
        }
        // This one opens the installer, so it replaces "Aktualizacja jest gotowa".
        WorkerAlerts.clear(context, "updates")
        manager.notify(CONFIRM_ID, NotificationCompat.Builder(context, CHANNEL)
            .setSmallIcon(android.R.drawable.stat_sys_download_done)
            .setContentTitle("Aktualizacja czeka na potwierdzenie")
            .setContentText("Dotknij, aby zainstalować nową wersję.")
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setAutoCancel(true)
            .setContentIntent(PendingIntent.getActivity(context, CONFIRM_ID, confirmation,
                PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT))
            .build())
    }

    private fun canNotify(context: Context): Boolean =
        Build.VERSION.SDK_INT < 33 ||
            context.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED

    /** Registered from the visible app, so it starts as "on screen". */
    @Synchronized
    private fun watchScreen(context: Context) {
        val application = context.applicationContext as? Application ?: return
        if (watching) return
        watching = true
        onScreen = true
        application.registerActivityLifecycleCallbacks(object : Application.ActivityLifecycleCallbacks {
            override fun onActivityResumed(activity: Activity) {
                onScreen = true
                (activity.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager).cancel(NOTIFICATION_ID)
            }
            override fun onActivityStopped(activity: Activity) { onScreen = false }
            override fun onActivityCreated(activity: Activity, state: Bundle?) {}
            override fun onActivityStarted(activity: Activity) {}
            override fun onActivityPaused(activity: Activity) {}
            override fun onActivitySaveInstanceState(activity: Activity, state: Bundle) {}
            override fun onActivityDestroyed(activity: Activity) {}
        })
    }
}

class WorkerPushService : FirebaseMessagingService() {
    override fun onCreate() {
        super.onCreate()
        WorkerPush.initialize(this)
    }

    override fun onMessageReceived(message: RemoteMessage) {
        if (message.data["kind"] == "panel_command") WorkerPush.show(this)
    }
}
