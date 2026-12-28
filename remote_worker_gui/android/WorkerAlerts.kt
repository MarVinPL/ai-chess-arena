package pl.marvin.aichessarena.worker

import android.app.Activity
import android.app.ActivityManager
import android.app.Application
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import androidx.core.app.NotificationCompat

/**
 * Issue #487: Android notifications about the three things worth picking the
 * phone up for. Fixed texts only; each has its own switch and its own Android
 * channel. Nothing is shown while the app is on screen.
 */
object WorkerAlerts {
    private const val PREFERENCES = "worker_alerts_v1"

    private enum class Alert(val key: String, val id: Int, val channel: String, val title: String, val text: String) {
        CONNECTION("connection", 9344, "Brak połączenia z Areną", "Brak połączenia z Areną",
            "Telefon nie ma kontaktu z Areną od co najmniej 3 minut."),
        JOBS("jobs", 9345, "Zatrzymane zadania", "Telefon przestał przyjmować zadania",
            "Dotknij, aby zobaczyć przyczynę i wznowić pracę."),
        UPDATES("updates", 9346, "Gotowa aktualizacja", "Aktualizacja jest gotowa",
            "Pobrana i sprawdzona. Dotknij, aby otworzyć Workera."),
    }

    @Volatile internal var onScreen = false
        private set
    private var watching = false

    private fun manager(context: Context) =
        context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager

    private fun find(key: String) = Alert.values().first { it.key == key }

    private fun enabled(context: Context, alert: Alert) =
        context.getSharedPreferences(PREFERENCES, Context.MODE_PRIVATE).getBoolean(alert.key, true)

    internal fun updatesEnabled(context: Context) = enabled(context, Alert.UPDATES)

    /** "allowed,connection,jobs,updates,openUpdates" as 0 or 1; the last one is said only once. Called by the page, so it also starts watching the screen. */
    @JvmStatic
    fun state(context: Context): String {
        watchScreen(context)
        return (listOf(manager(context).areNotificationsEnabled()) + Alert.values().map { enabled(context, it) } +
            WorkerUpdateReminder.takeUpdatesTab(context))
            .joinToString(",") { if (it) "1" else "0" }
    }

    @JvmStatic
    fun setEnabled(context: Context, key: String, on: Boolean) {
        val alert = find(key)
        check(context.getSharedPreferences(PREFERENCES, Context.MODE_PRIVATE).edit().putBoolean(key, on).commit())
        if (!on) manager(context).cancel(alert.id)
        if (!on && alert == Alert.UPDATES) WorkerUpdateReminder.hide(context)
    }

    /** Returns whether the notification was handed to Android. */
    @JvmStatic
    fun show(context: Context, key: String): Boolean {
        if (onScreen) return false
        val alert = find(key)
        return post(context, alert, alert.title, alert.text)
    }

    /** #1039: a closed app takes no jobs, so this shares their switch and channel. */
    fun showClosed(context: Context): Boolean = post(context, Alert.JOBS, "Worker został zamknięty",
        "Nie odbiera zadań ani poleceń Areny. Dotknij, aby go otworzyć.")

    private fun post(context: Context, alert: Alert, title: String, text: String): Boolean {
        val manager = manager(context)
        if (!enabled(context, alert) || !manager.areNotificationsEnabled()) return false
        val channel = "worker_alert_" + alert.key
        if (Build.VERSION.SDK_INT >= 26) {
            manager.createNotificationChannel(
                NotificationChannel(channel, alert.channel, NotificationManager.IMPORTANCE_DEFAULT))
        }
        val open = context.packageManager.getLaunchIntentForPackage(context.packageName) ?: return false
        manager.notify(alert.id, NotificationCompat.Builder(context, channel)
            .setSmallIcon(if (alert == Alert.UPDATES) android.R.drawable.stat_sys_download_done
                else android.R.drawable.stat_notify_error)
            .setContentTitle(title)
            .setContentText(text)
            .setAutoCancel(true)
            .setContentIntent(PendingIntent.getActivity(context, alert.id, open,
                PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT))
            .build())
        return true
    }

    @JvmStatic
    fun clear(context: Context, key: String) = manager(context).cancel(find(key).id)

    /** Android's own page with the channels of this app. */
    @JvmStatic
    fun openSettings(context: Context) {
        val intent = if (Build.VERSION.SDK_INT >= 26) {
            Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS).putExtra(Settings.EXTRA_APP_PACKAGE, context.packageName)
        } else {
            Intent(Settings.ACTION_SETTINGS)
        }
        context.startActivity(intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
    }

    private fun clearAll(context: Context) {
        Alert.values().forEach { manager(context).cancel(it.id) }
        WorkerUpdateReminder.hide(context)
    }

    @Synchronized
    private fun watchScreen(context: Context) {
        val application = context.applicationContext as? Application ?: return
        if (watching) return
        watching = true
        // The page may also load behind a locked screen, for example after an update.
        val process = ActivityManager.RunningAppProcessInfo()
        ActivityManager.getMyMemoryState(process)
        onScreen = process.importance <= ActivityManager.RunningAppProcessInfo.IMPORTANCE_FOREGROUND
        if (onScreen) clearAll(application)
        application.registerActivityLifecycleCallbacks(object : Application.ActivityLifecycleCallbacks {
            override fun onActivityResumed(activity: Activity) {
                onScreen = true
                clearAll(activity)
            }
            override fun onActivityStopped(activity: Activity) {
                onScreen = false
                WorkerUpdateReminder.show(activity.applicationContext, false)
            }
            override fun onActivityCreated(activity: Activity, state: Bundle?) {}
            override fun onActivityStarted(activity: Activity) {}
            override fun onActivityPaused(activity: Activity) {}
            override fun onActivitySaveInstanceState(activity: Activity, state: Bundle) {}
            override fun onActivityDestroyed(activity: Activity) {}
        })
    }
}
