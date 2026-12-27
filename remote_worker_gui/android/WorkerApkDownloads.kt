package pl.marvin.aichessarena.worker

import android.app.DownloadManager
import android.content.Context
import android.net.Uri
import java.io.File

/**
 * Issue #855: hands a Worker APK to the Android system DownloadManager, which
 * keeps downloading while the app is in the background, resumes after network
 * drops and shows progress in a notification.
 *
 * Only a transport, not reachable from the WebView: Rust chooses the address,
 * copies the file to private storage and checks its size and SHA-256 there.
 * The external files dir needs no storage permission.
 */
object WorkerApkDownloads {
    private const val DIR = "apk-incoming"
    // Marks this app's own APK downloads in DownloadManager, also after a restart.
    private const val LABEL = "Aktualizacja Workera "
    private val operation = Regex("^[0-9a-f]{64}$")

    /** Where DownloadManager puts the APK of this update. */
    @JvmStatic
    fun file(context: Context, operationId: String): String {
        require(operation.matches(operationId))
        val base = context.getExternalFilesDir(null) ?: error("Brak pamięci zewnętrznej aplikacji")
        return File(File(base, DIR), "$operationId.apk").absolutePath
    }

    /**
     * Returns the id of the download of this update: the one already known to the
     * system (also from before a restart of the app), otherwise a new one.
     */
    @JvmStatic
    fun start(context: Context, url: String, operationId: String, title: String): Long {
        require(url.startsWith("https://")) { "Niedozwolone źródło" }
        val staged = File(file(context, operationId))
        val label = LABEL + operationId.take(12)
        val manager = manager(context)
        var known = -1L
        val outdated = mutableListOf<Long>()
        manager.query(DownloadManager.Query()).use { c ->
            while (c != null && c.moveToNext()) {
                val description = c.getString(c.getColumnIndexOrThrow(DownloadManager.COLUMN_DESCRIPTION)) ?: ""
                if (!description.startsWith(LABEL)) continue
                val id = c.getLong(c.getColumnIndexOrThrow(DownloadManager.COLUMN_ID))
                val status = c.getInt(c.getColumnIndexOrThrow(DownloadManager.COLUMN_STATUS))
                val usable = description == label && known < 0 && status != DownloadManager.STATUS_FAILED &&
                    (status != DownloadManager.STATUS_SUCCESSFUL || staged.isFile)
                if (usable) known = id else outdated.add(id)
            }
        }
        // Removing a record also deletes its file.
        outdated.forEach { manager.remove(it) }
        if (known >= 0) return known
        // DownloadManager would pick another name if the file existed.
        check(!staged.exists() || staged.delete()) { "Nie można usunąć starego pliku" }
        return manager.enqueue(DownloadManager.Request(Uri.parse(url))
            .setTitle(title)
            .setDescription(label)
            .setMimeType("application/vnd.android.package-archive")
            .setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE)
            .setDestinationInExternalFilesDir(context, null, "$DIR/$operationId.apk")
            .addRequestHeader("User-Agent", "ai-chess-arena-worker-apk-staging")
            // Without it the GitHub API answers with JSON instead of the file.
            .addRequestHeader("Accept", "application/octet-stream"))
    }

    /** "status,bytesSoFar,reason" for one id, or "missing". */
    @JvmStatic
    fun query(context: Context, id: Long): String {
        manager(context).query(DownloadManager.Query().setFilterById(id)).use { c ->
            if (c == null || !c.moveToFirst()) return "missing"
            val status = c.getInt(c.getColumnIndexOrThrow(DownloadManager.COLUMN_STATUS))
            val soFar = c.getLong(c.getColumnIndexOrThrow(DownloadManager.COLUMN_BYTES_DOWNLOADED_SO_FAR))
            val reason = c.getInt(c.getColumnIndexOrThrow(DownloadManager.COLUMN_REASON))
            return "$status,$soFar,$reason"
        }
    }

    /** Forgets the download and deletes its file. */
    @JvmStatic
    fun remove(context: Context, id: Long): Int = manager(context).remove(id)

    private fun manager(context: Context): DownloadManager =
        context.getSystemService(Context.DOWNLOAD_SERVICE) as DownloadManager
}
