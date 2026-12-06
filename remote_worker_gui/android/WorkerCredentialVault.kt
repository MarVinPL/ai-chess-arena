package pl.marvin.aichessarena.worker

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import java.nio.charset.StandardCharsets
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/**
 * Persistent Android-only machine-token vault. The AES key never leaves
 * AndroidKeyStore; private SharedPreferences contain only AES-GCM ciphertext.
 *
 * Never fall back to clear-text preferences, Rust keyring mocks or localStorage.
 * A missing or corrupt key is NOT a valid token and must not be silently reset.
 * Same Android package + original signing certificate preserves this on update.
 */
object WorkerCredentialVault {
    private const val KEY_ALIAS = "pl.marvin.aichessarena.worker.credential.v1"
    private const val PREFERENCES = "worker_machine_credential_v1"
    private const val PREF_TOKEN = "worker_token_aes_gcm"
    private const val FORMAT: Byte = 1
    private const val TAG_BITS = 128
    private const val GCM_IV_LENGTH = 12
    private const val MAX_CREDENTIAL_BYTES = 1024
    private const val ENVELOPE_OVERHEAD = 1 + GCM_IV_LENGTH + TAG_BITS / 8
    // SharedPreferences can update memory even when disk commit fails.
    private var uncertain = false

    // Failure types carry no data. The ordinary JNI error remains generic.
    private class CommitUncertain : IllegalStateException("Credential commit outcome uncertain; restart and reconcile")
    private class EnvelopeInvalid : IllegalArgumentException("Corrupted token envelope")
    private class EnvelopeTypeInvalid : ClassCastException("Corrupted token envelope")
    private class RecordInvalid : IllegalArgumentException("Corrupted credential record")
    private class KeyUnavailable : IllegalStateException("Wrong Android Keystore key")

    // Called only for a failed existing token-status read, after JNI clears
    // the pending exception. Inspect types, never messages/causes or storage.
    @JvmStatic
    fun diagnosticReadFailure(failure: Throwable): Int = when (failure) {
        is CommitUncertain -> 1
        is EnvelopeInvalid, is EnvelopeTypeInvalid -> 2
        is RecordInvalid -> 3
        is KeyUnavailable, is java.security.UnrecoverableKeyException,
        is java.security.KeyStoreException,
        is android.security.keystore.KeyPermanentlyInvalidatedException,
        is android.security.keystore.UserNotAuthenticatedException -> 4
        is javax.crypto.AEADBadTagException -> 5
        else -> 0
    }

    private fun requireCertain() {
        check(!uncertain) { "Credential commit outcome uncertain; restart and reconcile" }
    }

    private fun key(allowCreate: Boolean): SecretKey {
        val store = KeyStore.getInstance("AndroidKeyStore")
        store.load(null)
        val existing = store.getKey(KEY_ALIAS, null)
        if (existing != null) {
            return existing as? SecretKey ?: throw KeyUnavailable()
        }
        check(allowCreate) { "Android Keystore key missing" }
        val generator = KeyGenerator.getInstance(
            KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore"
        )
        generator.init(
            KeyGenParameterSpec.Builder(
                KEY_ALIAS,
                KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT
            )
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                .build()
        )
        return generator.generateKey()
    }

    @JvmStatic
    @Synchronized
    fun save(context: Context, token: String) {
        requireCertain()
        require(token.length in 1..MAX_CREDENTIAL_BYTES && token.all { it in ' '..'~' }) {
            "Invalid credential record"
        }
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        val prefs = context.applicationContext.getSharedPreferences(PREFERENCES, Context.MODE_PRIVATE)
        // Verify existing ciphertext before replacing it; corruption is not absence.
        if (prefs.contains(PREF_TOKEN)) check(load(context) != null)
        cipher.init(Cipher.ENCRYPT_MODE, key(!prefs.contains(PREF_TOKEN)))
        val iv = cipher.iv
        require(iv.size == GCM_IV_LENGTH) { "Unexpected GCM IV" }
        val raw = token.toByteArray(StandardCharsets.US_ASCII)
        val encrypted = try { cipher.doFinal(raw) } finally { raw.fill(0) }
        val data = byteArrayOf(FORMAT) + iv + encrypted
        val encoded = Base64.encodeToString(data, Base64.NO_WRAP)
        uncertain = true
        if (!prefs.edit().putString(PREF_TOKEN, encoded).commit()) {
            throw IllegalStateException("Android failed to persist token")
        }
        uncertain = false
    }

    @JvmStatic
    @Synchronized
    fun load(context: Context): String? {
        if (uncertain) throw CommitUncertain()
        val prefs = context.applicationContext.getSharedPreferences(PREFERENCES, Context.MODE_PRIVATE)
        if (!prefs.contains(PREF_TOKEN)) return null
        val encoded = try {
            checkNotNull(prefs.getString(PREF_TOKEN, null))
        } catch (_: ClassCastException) { throw EnvelopeTypeInvalid() }
        if (encoded.length > ((MAX_CREDENTIAL_BYTES + ENVELOPE_OVERHEAD + 2) / 3) * 4) throw EnvelopeInvalid()
        val data = try {
            Base64.decode(encoded, Base64.NO_WRAP)
        } catch (_: IllegalArgumentException) { throw EnvelopeInvalid() }
        if (data.size !in (ENVELOPE_OVERHEAD + 1)..(ENVELOPE_OVERHEAD + MAX_CREDENTIAL_BYTES)
                || data[0] != FORMAT) throw EnvelopeInvalid()
        val iv = data.copyOfRange(1, 1 + GCM_IV_LENGTH)
        val ciphertext = data.copyOfRange(1 + GCM_IV_LENGTH, data.size)
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.DECRYPT_MODE, key(false), GCMParameterSpec(TAG_BITS, iv))
        // A wrong key, tampered data or restored ciphertext MUST fail closed.
        val bytes = cipher.doFinal(ciphertext)
        val plaintext = try { String(bytes, StandardCharsets.US_ASCII) } finally { bytes.fill(0) }
        if (!plaintext.all { it in ' '..'~' }) throw RecordInvalid()
        return plaintext
    }

    @JvmStatic
    @Synchronized
    fun clear(context: Context) {
        // Do not discard an unreadable credential via normal UI operations.
        if (load(context) == null) return
        uncertain = true
        if (!context.applicationContext.getSharedPreferences(PREFERENCES, Context.MODE_PRIVATE)
                .edit().remove(PREF_TOKEN).commit()) {
            throw IllegalStateException("Android failed to remove token")
        }
        uncertain = false
    }

    // Separate journal namespace and AES key per slot; never reuse token storage.
    private fun journalSlot(slot: String): String {
        require(slot == "pending-hold-v1" || slot == "pending-install-v1" || slot == "native-stop-v1")
        return slot
    }

    private fun journalKey(slot: String, create: Boolean): SecretKey {
        val alias = KEY_ALIAS + "." + journalSlot(slot)
        val store = KeyStore.getInstance("AndroidKeyStore")
        store.load(null)
        val existing = store.getKey(alias, null)
        if (existing != null) return existing as? SecretKey ?: error("Invalid journal key")
        check(create) { "Missing journal key" }
        val generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore")
        generator.init(KeyGenParameterSpec.Builder(alias,
            KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
            .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
            .setKeySize(256).build())
        return generator.generateKey()
    }

    @JvmStatic
    @Synchronized
    fun journalRoot(context: Context): String = context.applicationContext.noBackupFilesDir.absolutePath

    @JvmStatic
    @Synchronized
    fun journalLoad(context: Context, slot: String): String? {
        requireCertain()
        val name = journalSlot(slot)
        val prefs = context.applicationContext.getSharedPreferences("worker_update_journals_v1", Context.MODE_PRIVATE)
        if (!prefs.contains(name)) return null
        val encoded = checkNotNull(prefs.getString(name, null))
        require(encoded.length <= 5500)
        val data = Base64.decode(encoded, Base64.NO_WRAP)
        require(data.size in 30..4125 && data[0] == FORMAT)
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.DECRYPT_MODE, journalKey(name, false),
            GCMParameterSpec(TAG_BITS, data.copyOfRange(1, 13)))
        cipher.updateAAD(name.toByteArray(StandardCharsets.US_ASCII))
        val raw = cipher.doFinal(data.copyOfRange(13, data.size))
        return try { String(raw, StandardCharsets.UTF_8) } finally { raw.fill(0) }
    }

    @JvmStatic
    @Synchronized
    fun journalInsert(context: Context, slot: String, value: String) {
        val name = journalSlot(slot)
        check(journalLoad(context, name) == null)
        val raw = value.toByteArray(StandardCharsets.UTF_8)
        val encoded = try {
            require(raw.size in 1..4096)
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            cipher.init(Cipher.ENCRYPT_MODE, journalKey(name, true))
            require(cipher.iv.size == GCM_IV_LENGTH)
            cipher.updateAAD(name.toByteArray(StandardCharsets.US_ASCII))
            Base64.encodeToString(byteArrayOf(FORMAT) + cipher.iv + cipher.doFinal(raw), Base64.NO_WRAP)
        } finally { raw.fill(0) }
        uncertain = true
        check(context.applicationContext.getSharedPreferences("worker_update_journals_v1", Context.MODE_PRIVATE)
            .edit().putString(name, encoded).commit())
        uncertain = false
    }

    @JvmStatic
    @Synchronized
    fun journalDelete(context: Context, slot: String, expected: String) {
        require(slot != "native-stop-v1")
        val name = journalSlot(slot)
        check(journalLoad(context, name) == expected)
        uncertain = true
        check(context.applicationContext.getSharedPreferences("worker_update_journals_v1", Context.MODE_PRIVATE)
            .edit().remove(name).commit())
        uncertain = false
    }
    // Dedicated native-only entry point. Rust validates the coordinator receipt
    // and publishes its durable intent before entering this synchronized CAS.
    @JvmStatic
    @Synchronized
    fun journalDeleteNativeStop(context: Context, expected: String, binding: String) {
        requireCertain()
        val name = "native-stop-v1"
        require(expected.startsWith("STOP2\n") && expected.length <= 512)
        require(binding.length == 192 && binding.all { it in '0'..'9' || it in 'a'..'f' })
        fun digest(value: String): String = java.security.MessageDigest.getInstance("SHA-256")
            .digest(value.toByteArray(StandardCharsets.UTF_8))
            .joinToString("") { "%02x".format(it.toInt() and 0xff) }
        check(binding.substring(0, 64) == digest(expected))
        check(binding.substring(128) == digest(binding.substring(0, 128)))
        // Read the committed intent, not an unpublished stage. The app-private
        // directory is owned by the native journal and serialized by its gate.
        val dir = java.io.File(context.applicationContext.noBackupFilesDir, "native-stop-outbox-v2")
        val intent = java.io.File(dir, "stop-delete.intent")
        check(!java.io.File(dir, "stop-delete.stage").exists())
        check(!java.io.File(dir, "state.stage").exists())
        check(java.io.File(dir, "state.v1").readText() == "P")
        check(intent.isFile && intent.length() == 192L)
        val persisted = intent.readText(StandardCharsets.US_ASCII)
        check(persisted.length == 192 && persisted.all { it in '0'..'9' || it in 'a'..'f' })
        check(persisted.substring(0, 64) == binding.substring(0, 64))
        check(persisted.substring(128) == digest(persisted.substring(0, 128)))
        check(journalLoad(context, name) == expected)
        val prefs = context.applicationContext.getSharedPreferences("worker_update_journals_v1", Context.MODE_PRIVATE)
        uncertain = true
        check(prefs.edit().remove(name).commit())
        check(!prefs.contains(name))
        uncertain = false
    }

}
