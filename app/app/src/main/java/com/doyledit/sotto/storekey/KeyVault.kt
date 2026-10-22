// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.storekey

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Log
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import java.io.File
import java.security.KeyStore
import java.security.SecureRandom
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey

/** The phone's durable custodian of the 32-byte client-side store-encryption key. */
interface KeyVault {
    /**
     * Return the store key, generating and persisting it on the first call and reading it
     * back on later calls. The key is stable for the life of the install: it decrypts rows
     * the Mac wrote in earlier sessions, so it is never rotated here (config-and-secrets.md
     * section 8.2). This phone is the only durable holder; the Mac keeps it in RAM only.
     */
    suspend fun loadOrCreateStoreKey(): ByteArray

    /**
     * Replace the stored key with [key], the restore half of the backup path (issue #371).
     *
     * This is the one sanctioned way the key changes, and it is destructive: whatever the Mac
     * sealed under the previous key becomes unreadable. It exists so a reinstall or a new phone
     * can take over as custodian rather than orphaning the Mac's ciphertext, so the caller is
     * always a user who chose to restore a backup.
     *
     * Arguments:
     *     key: Exactly 32 bytes. A shorter or longer payload is rejected rather than persisted,
     *         since it could never be the key the Mac's store was sealed with.
     */
    suspend fun install(key: ByteArray)
}

/**
 * A [KeyVault] that persists the store key as a [KeyWrapper]-sealed blob in one app-private
 * file. Generation is once and atomic under a mutex, so two concurrent first-callers agree
 * on one key. The wrapper is the platform Keystore in production (see [AndroidStoreKeyVault])
 * and a plain AES key in tests.
 */
class WrappedFileKeyVault(
    private val file: File,
    private val wrapper: KeyWrapper,
    private val random: SecureRandom = SecureRandom(),
    private val ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
) : KeyVault {
    private val mutex = Mutex()

    override suspend fun loadOrCreateStoreKey(): ByteArray =
        withContext(ioDispatcher) {
            mutex.withLock {
                readExisting() ?: generateAndPersist()
            }
        }

    private fun readExisting(): ByteArray? {
        if (!file.exists()) return null
        val key =
            runCatching { wrapper.unwrap(file.readBytes()) }
                .getOrElse { cause ->
                    throw IllegalStateException(
                        "the store key file exists but could not be opened; refusing to " +
                            "overwrite it with a new key (the Mac's data was sealed with the old one)",
                        cause,
                    )
                }
        check(key.size == KEY_LEN) { "the store key file did not decrypt to a $KEY_LEN-byte key" }
        return key
    }

    override suspend fun install(key: ByteArray) {
        require(key.size == KEY_LEN) { "the store key must be exactly $KEY_LEN bytes" }
        // Under the same mutex as generation: a restore landing while a first turn is minting
        // a key must not leave the file holding one key and the caller holding another.
        withContext(ioDispatcher) { mutex.withLock { persist(key.copyOf()) } }
    }

    private fun generateAndPersist(): ByteArray = persist(ByteArray(KEY_LEN).also(random::nextBytes))

    private fun persist(key: ByteArray): ByteArray {
        // The temp file must live in the SAME directory as the target so the rename is an
        // atomic same-filesystem move. A null parent would put the temp in the system temp
        // dir and the cross-filesystem rename could fail, so the invariant is explicit here.
        val dir = requireNotNull(file.parentFile) { "the store key file must have a parent directory" }
        dir.mkdirs()
        val temp = File.createTempFile("store-key", ".tmp", dir)
        runCatching {
            temp.writeBytes(wrapper.wrap(key))
            check(temp.renameTo(file)) { "could not move the new store key into place" }
        }
            // A refused wrap (the Keystore can refuse outright) must not strand a zero-byte temp
            // file per attempt in the app's files dir.
            .onFailure { temp.delete() }
            .getOrThrow()
        return key
    }

    private companion object {
        const val KEY_LEN = 32
    }
}

/**
 * Pick the wrapper the store-key blob is sealed with.
 *
 * The Keystore wrapper is tried as found first. If it fails, it is rebuilt once over a fresh KEK,
 * but only when no blob exists: a KEK minted before [AndroidStoreKeyVault] allowed a
 * caller-provided nonce refused every wrap, so nothing was ever sealed under it and replacing it
 * loses nothing, whereas with a blob on disk that KEK may be the one that sealed it.
 *
 * When the Keystore stays unusable, the result depends on what is on disk. With no blob, or a
 * bare 32-byte blob the old fallback wrote, the key is (or already was) kept unwrapped, the
 * documented [IdentityKeyWrapper] fallback. With a wrapped blob it **fails closed**: falling back
 * to plaintext there would let a restore write the key over the wrapped blob unencrypted, so the
 * vault refuses to read or write until a later launch finds the Keystore working again.
 *
 * Arguments:
 *     blobLength: The store-key blob's size in bytes, or null when there is none.
 *     onFallback: Told why the Keystore was given up on, for the log.
 *     keystoreWrapper: Builds a proven Keystore wrapper, deleting the KEK first when `reset`.
 */
internal fun selectStoreKeyWrapper(
    blobLength: Long?,
    onFallback: (Throwable) -> Unit = {},
    keystoreWrapper: (reset: Boolean) -> KeyWrapper,
): KeyWrapper =
    runCatching { keystoreWrapper(false) }
        .recoverCatching { cause -> if (blobLength != null) throw cause else keystoreWrapper(true) }
        .getOrElse { cause ->
            if (blobLength == null || blobLength == Pbkdf2GcmEnvelope.STORE_KEY_LEN.toLong()) {
                onFallback(cause)
                IdentityKeyWrapper
            } else {
                RefusingKeyWrapper(cause)
            }
        }

/**
 * Stands in for the Keystore wrapper when a wrapped blob exists but the Keystore cannot open it.
 * Every call throws, so the key is neither read as garbage nor overwritten in the clear.
 *
 * Arguments:
 *     cause: Why the Keystore wrapper could not be built, carried on every refusal.
 */
private class RefusingKeyWrapper(private val cause: Throwable) : KeyWrapper {
    override fun wrap(plaintext: ByteArray): ByteArray = throw IllegalStateException(REFUSAL, cause)

    override fun unwrap(blob: ByteArray): ByteArray = throw IllegalStateException(REFUSAL, cause)

    private companion object {
        const val REFUSAL =
            "the Keystore cannot open the wrapped store key; refusing to read it or replace it unwrapped"
    }
}

/**
 * Builds the production [KeyVault]: a hardware-backed AES-256-GCM key-encryption key in the
 * `AndroidKeyStore` wraps the store-key blob, which lives in the app's private files dir.
 * When the Keystore cannot provide a key (some emulators, a wiped keystore), it falls back
 * to an unwrapped blob so the app still functions, mirroring the `node.key` 0600 fallback
 * for the iroh identity key (threat-model.md).
 */
object AndroidStoreKeyVault {
    /**
     * The wrapped store-key blob under the app's private files dir. Public so the settings
     * "erase everything" path can delete it (issue #363): the vault caches no key in memory,
     * so a file delete is enough and the next call regenerates, which is also the recovery
     * path if the Keystore state ever changes and an existing blob can no longer be unwrapped.
     */
    const val BLOB_FILE = "store-key.enc"

    private const val TAG = "StoreKeyVault"
    private const val KEK_ALIAS = "sotto_store_key_kek"
    private const val KEYSTORE = "AndroidKeyStore"
    private val PROBE = "sotto-store-key-probe".toByteArray()

    @Volatile private var instance: KeyVault? = null

    fun forContext(context: Context): KeyVault =
        instance ?: synchronized(this) {
            instance ?: build(context.applicationContext).also { instance = it }
        }

    private fun build(app: Context): KeyVault {
        val file = File(app.filesDir, BLOB_FILE)
        val wrapper =
            selectStoreKeyWrapper(
                blobLength = file.takeIf { it.exists() }?.length(),
                onFallback = { Log.w(TAG, "Keystore unavailable; storing the store key unwrapped", it) },
            ) { reset -> keystoreWrapper(reset) }
        return WrappedFileKeyVault(file, wrapper)
    }

    // Proven by a round trip rather than trusted, because the Keystore accepts a KEK it will
    // later refuse to encrypt with: the refusal only surfaces on the first wrap.
    private fun keystoreWrapper(reset: Boolean): KeyWrapper {
        if (reset) KeyStore.getInstance(KEYSTORE).apply { load(null) }.deleteEntry(KEK_ALIAS)
        val wrapper = AesGcmKeyWrapper(loadOrCreateKek())
        check(wrapper.unwrap(wrapper.wrap(PROBE)).contentEquals(PROBE)) { "the store key KEK failed a round trip" }
        return wrapper
    }

    private fun loadOrCreateKek(): SecretKey {
        val keystore = KeyStore.getInstance(KEYSTORE).apply { load(null) }
        (keystore.getEntry(KEK_ALIAS, null) as? KeyStore.SecretKeyEntry)?.let { return it.secretKey }
        val generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, KEYSTORE)
        generator.init(
            KeyGenParameterSpec.Builder(
                KEK_ALIAS,
                KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT,
            )
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                // AesGcmKeyWrapper supplies its own random 96-bit nonce per wrap, and the
                // Keystore's default randomized-IV mode refuses a caller nonce
                // (CALLER_NONCE_PROHIBITED), so without this every wrap failed on a real phone
                // while the JVM tests, on a software key, passed (#371).
                .setRandomizedEncryptionRequired(false)
                .build(),
        )
        return generator.generateKey()
    }
}
