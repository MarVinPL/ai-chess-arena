package pl.marvin.aichessarena.worker

import android.Manifest
import android.app.Activity
import android.app.ActivityManager
import android.app.DownloadManager
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.pm.PackageManager
import android.content.Context
import android.net.ConnectivityManager
import android.net.Uri
import android.os.Environment
import android.provider.DocumentsContract
import android.net.http.HttpEngine
import android.net.http.HttpException
import android.net.http.UrlRequest
import android.net.http.UrlResponseInfo
import android.os.Build
import java.io.File
import java.io.FileOutputStream
import java.net.URI
import java.nio.ByteBuffer
import java.security.MessageDigest
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Android 14+ OS networking stack (built into Android 16).
 *
 * The platform HttpEngine negotiates QUIC/HTTP3 when supported and otherwise
 * HTTPS/HTTP2. No Google Play Services or third-party paid transport.
 *
 * This bridge is NOT reachable from WebView. Only the trusted Rust Arena
 * model-registry path should invoke it; it validates URLs and bytes again.
 * Experimental transport remains dormant until verified registry assignment,
 * STOP/ACK and post-download GGUF verification are fully integrated.
 * One transfer, no persistent HTTP body cache, exactly one app-private GGUF.
 */
object WorkerQuicTransport {
    private const val MAX_BYTES = 16L * 1024 * 1024 * 1024
    private val busy = AtomicBoolean(false)
    // Registered by Rust before transfer; no capability is exposed to WebView.
    @JvmStatic
    private external fun nativePreparationAllowed(force: Boolean): Boolean

    // Display only. Registered by Rust together with the lease check.
    // `waiting` is the DownloadManager pause reason (1-4), 0 while bytes flow.
    @JvmStatic
    private external fun nativeTransferProgress(received: Long, total: Long, waiting: Int)

    // Issue #967: bytes hashed so far, for the progress bar only.
    @JvmStatic
    private external fun nativeVerifyProgress(checked: Long, total: Long)

    private const val MODEL_CHANNEL = "worker_model_check"
    private const val MODEL_NOTIFICATION_ID = 4967

    private fun mayNotify(context: Context): Boolean = Build.VERSION.SDK_INT < 33 ||
        context.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) ==
            PackageManager.PERMISSION_GRANTED

    /** The person just pressed „Pobierz”: the moment to ask for notifications. */
    private fun askForNotifications(context: Context) {
        if (mayNotify(context)) return
        (context as? Activity)?.let { activity ->
            activity.runOnUiThread {
                activity.requestPermissions(
                    arrayOf(Manifest.permission.POST_NOTIFICATIONS), MODEL_NOTIFICATION_ID)
            }
        }
    }

    /**
     * Issue #967: one quiet notification while the downloaded model is checked
     * and with the result. Without the permission it does nothing.
     */
    @JvmStatic
    fun notifyModel(context: Context, text: String, permille: Int, ongoing: Boolean) {
        if (!mayNotify(context)) return
        val manager = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        manager.createNotificationChannel(NotificationChannel(
            MODEL_CHANNEL, "Pobieranie modeli", NotificationManager.IMPORTANCE_LOW))
        val builder = Notification.Builder(context, MODEL_CHANNEL)
            .setSmallIcon(if (ongoing) android.R.drawable.stat_sys_download
                else android.R.drawable.stat_sys_download_done)
            .setContentTitle("Worker: model")
            .setContentText(text)
            .setStyle(Notification.BigTextStyle().bigText(text))
            .setOnlyAlertOnce(true)
            .setOngoing(ongoing)
            .setAutoCancel(!ongoing)
        if (permille >= 0) builder.setProgress(1000, permille.coerceIn(0, 1000), false)
        context.packageManager.getLaunchIntentForPackage(context.packageName)?.let { intent ->
            builder.setContentIntent(PendingIntent.getActivity(context, 0, intent,
                PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT))
        }
        manager.notify(MODEL_NOTIFICATION_ID, builder.build())
    }

    private fun requirePreparation(force: Boolean = false) {
        check(nativePreparationAllowed(force)) { "Arena cofnęła rezerwację pobierania" }
    }

    private val hex = Regex("^[0-9a-f]{64}$")
    private val pinned = Regex(
        "^/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/resolve/[0-9a-fA-F]{40}/[A-Za-z0-9_.-]+\\.gguf$"
    )
    // Hugging Face moves its storage between CDN hosts (us.aws.cdn.hf.co since 12.2026).
    // The bytes are still accepted only with the approved size and SHA-256.
    private fun trustedHost(host: String?): Boolean =
        host == "huggingface.co" || (host != null && host.endsWith(".hf.co"))

    private fun canonicalUri(raw: String): URI {
        val uri = URI(raw)
        require(uri.scheme == "https" && uri.port == -1 && uri.rawUserInfo == null)
        require(uri.rawFragment == null)
        require(trustedHost(uri.host) && !uri.rawPath.contains("%")) { "Untrusted GGUF host: ${uri.host}" }
        return uri
    }

    private fun approvedUri(raw: String): URI {
        val uri = canonicalUri(raw)
        require(uri.host == "huggingface.co" && uri.rawQuery == null)
        require(pinned.matches(uri.rawPath))
        return uri
    }

    /**
     * No GGUF download. Fixed HTTPS HEAD probe for a network diagnostic only.
     * A fresh QUIC connection may negotiate HTTP/2 until server Alt-Svc is known.
     * The result is NOT evidence of model availability or Arena authentication.
     */
    @JvmStatic
    fun probeProtocol(context: Context): String {
        require(Build.VERSION.SDK_INT >= 34)
        val target = "https://huggingface.co/robots.txt"
        val executor = Executors.newSingleThreadExecutor()
        var engine: HttpEngine? = null
        var request: UrlRequest? = null
        val done = CountDownLatch(1)
        var result: String? = null
        var failure: String? = null
        try {
            engine = HttpEngine.Builder(context)
                .setEnableQuic(true)
                .setEnableHttp2(true)
                .build()
            val callback = object : UrlRequest.Callback {
                override fun onRedirectReceived(
                    request: UrlRequest, info: UrlResponseInfo, newLocationUrl: String
                ) {
                    failure = "Redirect in QUIC probe"
                    request.cancel()
                }
                override fun onResponseStarted(request: UrlRequest, info: UrlResponseInfo) {
                    if (info.httpStatusCode !in 200..299) {
                        failure = "QUIC probe returned HTTP ${info.httpStatusCode}"
                    } else {
                        result = info.negotiatedProtocol
                    }
                    // HEAD has no response body; complete the callback lifecycle.
                    request.cancel()
                }
                override fun onReadCompleted(
                    request: UrlRequest, info: UrlResponseInfo, byteBuffer: ByteBuffer
                ) {
                    failure = "Unexpected body in HEAD response"
                    request.cancel()
                }
                override fun onSucceeded(request: UrlRequest, info: UrlResponseInfo) {
                    done.countDown()
                }
                override fun onFailed(
                    request: UrlRequest, info: UrlResponseInfo?, exception: HttpException
                ) {
                    failure = "QUIC network probe failed"
                    done.countDown()
                }
                override fun onCanceled(request: UrlRequest, info: UrlResponseInfo?) {
                    done.countDown()
                }
            }
            request = engine.newUrlRequestBuilder(target, executor, callback)
                .setHttpMethod("HEAD")
                .build()
            request.start()
            check(done.await(20, TimeUnit.SECONDS)) { "QUIC probe timeout" }
            check(failure == null && result != null) { failure ?: "QUIC probe failed" }
            return result
        } finally {
            try { request?.cancel() } catch (_: Exception) {}
            try { engine?.shutdown() } catch (_: Exception) {}
            executor.shutdownNow()
        }
    }

    private const val INCOMING = "gguf-incoming"

    // Shared model folder (#959): one copy of each GGUF for the official and the
    // test app. Android gives the other app's files only through the folder the
    // person picked, so everything goes through that grant.
    private const val SHARED_FOLDER = "AiChessArena"
    private const val SHARED_TREE_ID = "primary:Download/$SHARED_FOLDER"
    private val sharedName = Regex("^[0-9a-f]{64}\\.gguf$")

    private fun sharedTree(context: Context): Uri? = context.contentResolver.persistedUriPermissions
        .firstOrNull {
            it.isReadPermission && it.isWritePermission &&
                DocumentsContract.getTreeDocumentId(it.uri) == SHARED_TREE_ID
        }?.uri

    private fun sharedDocuments(context: Context, tree: Uri): Map<String, Uri> {
        val found = mutableMapOf<String, Uri>()
        context.contentResolver.query(
            DocumentsContract.buildChildDocumentsUriUsingTree(tree, SHARED_TREE_ID),
            arrayOf(DocumentsContract.Document.COLUMN_DOCUMENT_ID, DocumentsContract.Document.COLUMN_DISPLAY_NAME),
            null, null, null
        )?.use { cursor ->
            while (cursor.moveToNext()) {
                val name = cursor.getString(1) ?: continue
                if (sharedName.matches(name)) {
                    found[name] = DocumentsContract.buildDocumentUriUsingTree(tree, cursor.getString(0))
                }
            }
        }
        return found
    }

    private fun sharedDocument(context: Context, sha256: String): Uri? =
        sharedTree(context)?.let { sharedDocuments(context, it)["$sha256.gguf"] }

    /** Read-only descriptor owned by the caller, or -1 when the folder has no such file. */
    @JvmStatic
    fun openSharedModel(context: Context, sha256: String): Int = try {
        require(hex.matches(sha256))
        sharedDocument(context, sha256)
            ?.let { context.contentResolver.openFileDescriptor(it, "r")?.detachFd() } ?: -1
    } catch (e: Exception) {
        -1
    }

    @JvmStatic
    fun sharedModelDigests(context: Context): String = try {
        sharedTree(context)?.let { tree ->
            sharedDocuments(context, tree).keys.joinToString("\n") { it.removeSuffix(".gguf") }
        } ?: ""
    } catch (e: Exception) {
        ""
    }

    @JvmStatic
    fun removeSharedModel(context: Context, sha256: String): Boolean = try {
        require(hex.matches(sha256))
        sharedDocument(context, sha256)
            ?.let { DocumentsContract.deleteDocument(context.contentResolver, it) } ?: false
    } catch (e: Exception) {
        false
    }

    @JvmStatic
    fun sharedFolderReady(context: Context): Boolean = sharedTree(context) != null

    /** True while this app's own system download of the shared file is unfinished. */
    private fun ownDownloadUnfinished(context: Context, title: String): Boolean =
        manager(context).query(DownloadManager.Query().setFilterByStatus(
            DownloadManager.STATUS_PENDING or DownloadManager.STATUS_RUNNING or DownloadManager.STATUS_PAUSED
        )).use { c ->
            var found = false
            while (c != null && c.moveToNext()) {
                if (c.getString(c.getColumnIndexOrThrow(DownloadManager.COLUMN_TITLE)) == title) found = true
            }
            found
        }

    private fun downloadShared(
        context: Context, sourceUrl: String, sha256: String,
        expectedBytes: Long, reserveBytes: Long
    ): String {
        var id = -1L
        if (sharedDocument(context, sha256) == null ||
            ownDownloadUnfinished(context, downloadTitle(sha256, true))) {
            id = fetchInBackground(context, sourceUrl, sha256, expectedBytes, reserveBytes, true).second
        }
        val document = checkNotNull(sharedDocument(context, sha256)) { "Brak pliku modelu we wspólnym folderze" }
        val sha = MessageDigest.getInstance("SHA-256")
        var received = 0L
        val header = ByteArray(4)
        checkNotNull(context.contentResolver.openInputStream(document)) { "Nie można odczytać pliku modelu" }.use { input ->
            val bytes = ByteArray(1024 * 1024)
            while (true) {
                val count = input.read(bytes)
                if (count < 0) break
                for (i in 0 until count) {
                    if (received + i >= header.size) break
                    header[(received + i).toInt()] = bytes[i]
                }
                received = Math.addExact(received, count.toLong())
                check(received <= expectedBytes) { "Plik modelu jest większy niż zatwierdzony" }
                sha.update(bytes, 0, count)
                nativeVerifyProgress(received, expectedBytes)
            }
        }
        val actual = sha.digest().joinToString("") { "%02x".format(it) }
        if (received != expectedBytes || actual != sha256 ||
            !header.contentEquals(byteArrayOf(71, 71, 85, 70))) {
            // Only our own download is removed; a file of the other app is left alone.
            if (id >= 0) manager(context).remove(id)
            error(if (id < 0 && received < expectedBytes) "Plik modelu we wspólnym folderze jest niepełny"
                else "Suma SHA-256 modelu się nie zgadza")
        }
        requirePreparationAfterTransfer()
        // The DownloadManager entry stays: removing it would delete the file.
        return "download-manager"
    }

    /** DownloadManager COLUMN_REASON of a failed download: an HTTP code or ERROR_*. */
    private fun failureText(reason: Int): String = when (reason) {
        in 400..599 -> "serwer modeli odpowiedział HTTP $reason"
        DownloadManager.ERROR_FILE_ERROR -> "błąd zapisu pliku"
        DownloadManager.ERROR_UNHANDLED_HTTP_CODE -> "nieobsłużona odpowiedź serwera modeli"
        DownloadManager.ERROR_HTTP_DATA_ERROR -> "błąd sieci w trakcie pobierania"
        DownloadManager.ERROR_TOO_MANY_REDIRECTS -> "za dużo przekierowań"
        DownloadManager.ERROR_INSUFFICIENT_SPACE -> "za mało miejsca na telefonie"
        DownloadManager.ERROR_DEVICE_NOT_FOUND -> "brak pamięci na pliki aplikacji"
        DownloadManager.ERROR_CANNOT_RESUME -> "serwer nie pozwala wznowić pobierania"
        DownloadManager.ERROR_FILE_ALREADY_EXISTS -> "plik już istnieje"
        else -> "nieznany błąd Androida"
    }

    /** The bytes are here, but the Arena's approval may have ended during a long transfer. */
    private fun requirePreparationAfterTransfer() {
        check(nativePreparationAllowed(true)) {
            "Zgoda Areny wygasła lub została cofnięta. Pobrany plik został, dotknij „Pobierz” jeszcze raz"
        }
    }

    private fun downloadTitle(sha256: String, shared: Boolean) =
        "Model ${sha256.take(12)}" + if (shared) " (shared)" else ""

    /**
     * Issue #854: the Android system DownloadManager keeps downloading while the app
     * is in the background and resumes after network drops. It can only write to the
     * app's external files dir, so the result is staged there.
     * A download started earlier for the same file is picked up again.
     */
    private fun fetchInBackground(
        context: Context, sourceUrl: String, sha256: String,
        expectedBytes: Long, reserveBytes: Long, shared: Boolean
    ): Pair<File, Long> {
        val manager = context.getSystemService(Context.DOWNLOAD_SERVICE) as DownloadManager
        val external = context.getExternalFilesDir(null) ?: error("Brak pamięci na pliki aplikacji")
        val dir = if (shared) File(
            Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS), SHARED_FOLDER
        ) else File(external, INCOMING)
        check(dir.isDirectory || dir.mkdir()) { "Nie można utworzyć folderu pobierania" }
        val staged = File(dir, "$sha256.gguf")
        val title = downloadTitle(sha256, shared)

        var id = -1L
        manager.query(DownloadManager.Query()).use { c ->
            while (id < 0 && c != null && c.moveToNext()) {
                val same = c.getString(c.getColumnIndexOrThrow(DownloadManager.COLUMN_TITLE)) == title
                if (!same) continue
                val found = c.getLong(c.getColumnIndexOrThrow(DownloadManager.COLUMN_ID))
                val status = c.getInt(c.getColumnIndexOrThrow(DownloadManager.COLUMN_STATUS))
                val usable = status != DownloadManager.STATUS_FAILED &&
                    (status != DownloadManager.STATUS_SUCCESSFUL || staged.length() == expectedBytes)
                if (usable) id = found else manager.remove(found)
            }
        }
        if (id < 0) {
            val network = context.getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager
            check(!network.isActiveNetworkMetered) { "Połącz się z Wi-Fi, aby pobrać model" }
            check(!staged.exists() || staged.delete()) { "GGUF stale download cleanup unverified" }
            // Private mode: the system copy and the private copy exist for a moment.
            check(external.usableSpace >=
                Math.addExact(Math.multiplyExact(expectedBytes, if (shared) 1L else 2L), reserveBytes)) {
                "insufficient_storage"
            }
            id = manager.enqueue(DownloadManager.Request(Uri.parse(sourceUrl))
                .setTitle(title)
                .setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE)
                .setAllowedOverMetered(false)
                .setAllowedOverRoaming(false)
                .apply {
                    if (shared) setDestinationInExternalPublicDir(
                        Environment.DIRECTORY_DOWNLOADS, "$SHARED_FOLDER/$sha256.gguf")
                    else setDestinationInExternalFilesDir(context, null, "$INCOMING/$sha256.gguf")
                })
        }

        val deadline = System.nanoTime() + TimeUnit.HOURS.toNanos(2)
        while (true) {
            var status = -1
            var reason = 0
            var soFar = 0L
            manager.query(DownloadManager.Query().setFilterById(id)).use { c ->
                if (c != null && c.moveToFirst()) {
                    status = c.getInt(c.getColumnIndexOrThrow(DownloadManager.COLUMN_STATUS))
                    reason = c.getInt(c.getColumnIndexOrThrow(DownloadManager.COLUMN_REASON))
                    soFar = c.getLong(c.getColumnIndexOrThrow(DownloadManager.COLUMN_BYTES_DOWNLOADED_SO_FAR))
                }
            }
            check(status != -1) { "Pobieranie modelu anulowane" }
            if (status == DownloadManager.STATUS_FAILED) {
                manager.remove(id)
                error("${failureText(reason)}, kod $reason")
            }
            if (soFar > expectedBytes) {
                manager.remove(id)
                error("Plik modelu jest większy niż zatwierdzony")
            }
            nativeTransferProgress(soFar.coerceAtLeast(0L), expectedBytes,
                if (status == DownloadManager.STATUS_PAUSED) reason else 0)
            if (status == DownloadManager.STATUS_SUCCESSFUL) return Pair(staged, id)
            check(System.nanoTime() < deadline) { "Pobieranie modelu trwało za długo" }
            Thread.sleep(1000)
        }
    }

    /**
     * The system may cut the app's own connections in the background (seen on HyperOS).
     * With the "Działaj w tle" service they go on, so nothing waits for the screen.
     */
    private fun awaitForeground() {
        val state = ActivityManager.RunningAppProcessInfo()
        val deadline = System.nanoTime() + TimeUnit.HOURS.toNanos(2)
        while (true) {
            if (WorkerBackground.isRunning()) return
            ActivityManager.getMyMemoryState(state)
            if (state.importance <= ActivityManager.RunningAppProcessInfo.IMPORTANCE_FOREGROUND) return
            check(System.nanoTime() < deadline) { "Zapis modelu trwał za długo" }
            Thread.sleep(1000)
        }
    }

    /**
     * Only callable from a trusted worker thread; synchronous JNI boundary.
     * Rust must still rehash the final file and require an active registry
     * approval before marking any model as READY.
     */
    @JvmStatic
    fun downloadApproved(
        context: Context, sourceUrl: String, sha256: String,
        expectedBytes: Long, reserveBytes: Long
    ): String {
        require(Build.VERSION.SDK_INT >= 34)
        require(hex.matches(sha256))
        require(expectedBytes in 4..MAX_BYTES && reserveBytes >= 0)
        approvedUri(sourceUrl)
        requirePreparation(true)
        askForNotifications(context)
        check(busy.compareAndSet(false, true)) { "Inne pobieranie modelu już trwa" }
        var partial: File? = null
        try {
            val root = File(context.filesDir, "worker-gguf-models")
            check((root.isDirectory || root.mkdir()) && !java.nio.file.Files.isSymbolicLink(root.toPath()))
            val complete = File(root, "$sha256.gguf")
            check(!java.nio.file.Files.exists(complete.toPath(), java.nio.file.LinkOption.NOFOLLOW_LINKS)) { "GGUF target exists; validate/reconcile through Rust" }
            val pending = File(root, "$sha256.gguf.partial")
            // Only this function writes the staging file, and `busy` excludes a second
            // transfer in the single app process: a leftover is from a killed process.
            // The shared folder needs this too: Rust refuses the model while it exists.
            if (java.nio.file.Files.isRegularFile(pending.toPath(), java.nio.file.LinkOption.NOFOLLOW_LINKS)) {
                check(pending.delete()) { "GGUF stale partial cleanup unverified" }
            }
            if (sharedTree(context) != null) {
                return downloadShared(context, sourceUrl, sha256, expectedBytes, reserveBytes)
            }

            val (staged, id) = fetchInBackground(context, sourceUrl, sha256, expectedBytes, reserveBytes, false)

            check(pending.createNewFile()) { "GGUF partial exists; require trusted reconciliation" }
            partial = pending
            check(root.usableSpace >= Math.addExact(expectedBytes, reserveBytes)) {
                "insufficient_storage"
            }
            val sha = MessageDigest.getInstance("SHA-256")
            var received = 0L
            val header = ByteArray(4)
            staged.inputStream().use { input ->
                FileOutputStream(pending, false).use { stream ->
                    val bytes = ByteArray(1024 * 1024)
                    while (true) {
                        val count = input.read(bytes)
                        if (count < 0) break
                        for (i in 0 until count) {
                            if (received + i >= header.size) break
                            header[(received + i).toInt()] = bytes[i]
                        }
                        received = Math.addExact(received, count.toLong())
                        check(received <= expectedBytes) { "Plik modelu jest większy niż zatwierdzony" }
                        stream.write(bytes, 0, count)
                        sha.update(bytes, 0, count)
                        nativeVerifyProgress(received, expectedBytes)
                    }
                    stream.fd.sync()
                }
            }
            val actual = sha.digest().joinToString("") { "%02x".format(it) }
            if (received != expectedBytes || actual != sha256 ||
                !header.contentEquals(byteArrayOf(71, 71, 85, 70))) {
                // A bad download must not be picked up again.
                manager(context).remove(id)
                error("Suma SHA-256 modelu się nie zgadza")
            }
            check(root.usableSpace >= reserveBytes) { "insufficient_storage" }
            check(!java.nio.file.Files.exists(complete.toPath(), java.nio.file.LinkOption.NOFOLLOW_LINKS)) { "GGUF target already exists" }
            awaitForeground()
            // If the Arena's approval ran out meanwhile, the downloaded file stays and the
            // next attempt only verifies it.
            requirePreparationAfterTransfer()
            java.nio.file.Files.move(pending.toPath(), complete.toPath(), java.nio.file.StandardCopyOption.ATOMIC_MOVE)
            manager(context).remove(id)
            return "download-manager"
        } finally {
            // The published target is never deleted on error, only our own
            // incomplete staging file. No recursive cleanup.
            partial?.let {
                val path = it.toPath()
                java.nio.file.Files.deleteIfExists(path)
                check(java.nio.file.Files.notExists(path, java.nio.file.LinkOption.NOFOLLOW_LINKS)) {
                    "GGUF partial cleanup unverified"
                }
            }
            busy.set(false)
        }
    }

    /** Opens the system folder picker at Download/AiChessArena. */
    @JvmStatic
    fun pickProbeFolder(context: Context): String = try {
        context.startActivity(
            android.content.Intent(context, WorkerFolderProbeActivity::class.java)
                .addFlags(android.content.Intent.FLAG_ACTIVITY_NEW_TASK)
        )
        "Wybierz folder w oknie systemu."
    } catch (e: Exception) {
        "Nie udało się otworzyć wyboru folderu: ${e.javaClass.simpleName} (${e.message})"
    }

    private fun manager(context: Context): DownloadManager =
        context.getSystemService(Context.DOWNLOAD_SERVICE) as DownloadManager
}

/** Asks once for one folder and remembers the permission. */
class WorkerFolderProbeActivity : android.app.Activity() {
    override fun onCreate(savedInstanceState: android.os.Bundle?) {
        super.onCreate(savedInstanceState)
        if (savedInstanceState != null) return
        val start = DocumentsContract.buildDocumentUri(
            "com.android.externalstorage.documents", "primary:Download/AiChessArena"
        )
        startActivityForResult(
            android.content.Intent(android.content.Intent.ACTION_OPEN_DOCUMENT_TREE)
                .putExtra(DocumentsContract.EXTRA_INITIAL_URI, start),
            1
        )
    }

    @Deprecated("Deprecated in Java")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: android.content.Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        val tree = data?.data
        if (resultCode == RESULT_OK && tree != null) {
            contentResolver.takePersistableUriPermission(tree,
                android.content.Intent.FLAG_GRANT_READ_URI_PERMISSION or
                    android.content.Intent.FLAG_GRANT_WRITE_URI_PERMISSION)
        }
        finish()
    }
}
