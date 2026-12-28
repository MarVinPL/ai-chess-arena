package pl.marvin.aichessarena.worker

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.os.BatteryManager
import android.os.Build
import android.os.PowerManager
import androidx.core.content.ContextCompat
import org.json.JSONArray
import org.json.JSONObject
import java.io.File

/**
 * #1083: what Android does with the phone while "Działaj w tle" is on, one JSON line per event.
 * It only watches; nothing here changes how the Worker plays. android_sleep_diary.rs adds the
 * silences and sends the lines to the Arena.
 */
object WorkerSleepDiary {
    private const val FILE = "worker-sleep-diary-v1.jsonl"
    private const val MAX_LINES = 1200
    private const val KEPT_LINES = 1000
    // API 33; written out because the constant does not exist on older systems.
    private const val LIGHT_IDLE = "android.os.action.LIGHT_DEVICE_IDLE_MODE_CHANGED"
    private var lines: ArrayList<String>? = null
    private var receiver: BroadcastReceiver? = null

    /** Service callbacks and broadcasts run on the main thread. */
    fun start(context: Context) {
        if (receiver != null) return
        val app = context.applicationContext
        val watcher = object : BroadcastReceiver() {
            override fun onReceive(ignored: Context, intent: Intent) {
                val power = app.getSystemService(Context.POWER_SERVICE) as PowerManager
                val kind = when (intent.action) {
                    PowerManager.ACTION_DEVICE_IDLE_MODE_CHANGED ->
                        if (power.isDeviceIdleMode) "doze_on" else "doze_off"
                    LIGHT_IDLE -> if (light(power) == true) "light_on" else "light_off"
                    Intent.ACTION_SCREEN_ON -> "screen_on"
                    Intent.ACTION_SCREEN_OFF -> "screen_off"
                    Intent.ACTION_POWER_CONNECTED -> "power_on"
                    Intent.ACTION_POWER_DISCONNECTED -> "power_off"
                    else -> return
                }
                note(app, kind, "{}")
            }
        }
        val filter = IntentFilter(PowerManager.ACTION_DEVICE_IDLE_MODE_CHANGED)
        for (action in listOf(LIGHT_IDLE, Intent.ACTION_SCREEN_ON, Intent.ACTION_SCREEN_OFF,
            Intent.ACTION_POWER_CONNECTED, Intent.ACTION_POWER_DISCONNECTED)) filter.addAction(action)
        runCatching {
            ContextCompat.registerReceiver(app, watcher, filter, ContextCompat.RECEIVER_NOT_EXPORTED)
            receiver = watcher
            note(app, "on", "{}")
        }
    }

    fun stop(context: Context) {
        val watcher = receiver ?: return
        receiver = null
        val app = context.applicationContext
        runCatching { app.unregisterReceiver(watcher) }
        note(app, "off", "{}")
    }

    /** Adds one line with the phone's state now. `extra` is a JSON object with more fields. */
    @JvmStatic
    fun note(context: Context, kind: String, extra: String): Boolean = runCatching {
        val power = context.getSystemService(Context.POWER_SERVICE) as PowerManager
        // The last battery broadcast, which Android keeps; nothing is registered.
        val battery = context.registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED))
        val level = battery?.getIntExtra(BatteryManager.EXTRA_LEVEL, -1) ?: -1
        val scale = battery?.getIntExtra(BatteryManager.EXTRA_SCALE, -1) ?: -1
        val plugged = when (kind) {
            "power_on" -> true
            "power_off" -> false
            else -> (battery?.getIntExtra(BatteryManager.EXTRA_PLUGGED, 0) ?: 0) != 0
        }
        val line = JSONObject(extra)
            .put("kind", kind)
            .put("doze", power.isDeviceIdleMode)
            .put("light", light(power) ?: JSONObject.NULL)
            .put("screen", power.isInteractive)
            .put("power", plugged)
            .put("battery", if (level in 0..scale && scale > 0) level * 100 / scale else JSONObject.NULL)
            .put("exempt", power.isIgnoringBatteryOptimizations(context.packageName))
            .put("saver", power.isPowerSaveMode)
        append(context, line)
        true
    }.getOrDefault(false)

    /** The oldest lines as a JSON array, or "[]". */
    @JvmStatic
    @Synchronized
    fun pending(context: Context, limit: Int): String {
        val batch = JSONArray()
        load(context).take(limit).forEach { batch.put(JSONObject(it)) }
        return batch.toString()
    }

    /** The Arena has everything up to `lastAt`; Long.MAX_VALUE empties the diary. */
    @JvmStatic
    @Synchronized
    fun forget(context: Context, lastAt: Long) {
        val all = load(context)
        if (all.removeAll { at(it) <= lastAt }) save(context, all)
    }

    @Synchronized
    private fun append(context: Context, line: JSONObject) {
        val all = load(context)
        // Strictly growing, so a line has one identity even when the clock is set back a little.
        val now = maxOf(System.currentTimeMillis(), (all.lastOrNull()?.let(::at) ?: 0L) + 1)
        val text = line.put("at", now).toString()
        all.add(text)
        if (all.size > MAX_LINES) {
            all.subList(0, all.size - KEPT_LINES).clear()
            save(context, all)
        } else {
            file(context).appendText(text + "\n")
        }
    }

    private fun light(power: PowerManager): Boolean? =
        if (Build.VERSION.SDK_INT >= 33) power.isDeviceLightIdleMode else null

    private fun at(line: String): Long = JSONObject(line).getLong("at")

    private fun file(context: Context) = File(context.filesDir, FILE)

    /** A line cut off when the process was killed is skipped. */
    private fun load(context: Context): ArrayList<String> = lines ?: ArrayList(
        runCatching { file(context).readLines() }.getOrDefault(emptyList())
            .filter { runCatching { at(it) }.isSuccess }
    ).also { lines = it }

    private fun save(context: Context, all: List<String>) {
        val next = File(context.filesDir, "$FILE.tmp")
        next.writeText(all.joinToString("") { it + "\n" })
        if (!next.renameTo(file(context))) next.delete()
    }
}
