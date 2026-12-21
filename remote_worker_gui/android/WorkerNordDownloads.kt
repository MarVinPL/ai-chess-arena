package pl.marvin.aichessarena.worker

import android.app.DownloadManager
import android.content.Context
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
}
