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

/** The store-encryption key's only valid length, in bytes, wherever it is held or carried. */
const val STORE_KEY_LEN = 32

// The name a key write is staged under before it is renamed over the blob.
private const val TEMP_PREFIX = "store-key"
private const val TEMP_SUFFIX = ".tmp"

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
     *         since it could never be the key the Mac's store was sealed with. The caller wipes
     *         the array once this returns, so an implementation must copy what it keeps.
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
        check(key.size == STORE_KEY_LEN) { "the store key file did not decrypt to a $STORE_KEY_LEN-byte key" }
        return key
    }

    override suspend fun install(key: ByteArray) {
        require(key.size == STORE_KEY_LEN) { "the store key must be exactly $STORE_KEY_LEN bytes" }
        // Under the same mutex as generation: a restore landing while a first turn is minting
        // a key must not leave the file holding one key and the caller holding another.
        withContext(ioDispatcher) { mutex.withLock { persist(key.copyOf()) } }
    }

    private fun generateAndPersist(): ByteArray = persist(ByteArray(STORE_KEY_LEN).also(random::nextBytes))

    private fun persist(key: ByteArray): ByteArray {
        // The temp file must live in the SAME directory as the target so the rename is an
        // atomic same-filesystem move. A null parent would put the temp in the system temp
        // dir and the cross-filesystem rename could fail, so the invariant is explicit here.
        val dir = requireNotNull(file.parentFile) { "the store key file must have a parent directory" }
        dir.mkdirs()
        val temp = File.createTempFile(TEMP_PREFIX, TEMP_SUFFIX, dir)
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
}

/**
 * Pick the wrapper the store-key blob is sealed with.
 *
 * A Keystore-wrapped blob is always `nonce || key || tag`, 60 bytes, so a bare 32-byte blob can
 * only be the key the old [IdentityKeyWrapper] fallback wrote in the clear. Either way, no blob
 * or a bare one means nothing was ever sealed under the current KEK.
 *
 * The Keystore wrapper is tried as found first. If it fails, it is rebuilt once over a fresh KEK,
 * but only when nothing was sealed under it: a KEK minted before [AndroidStoreKeyVault] allowed a
 * caller-provided nonce refused every wrap, so replacing it loses nothing, whereas with a wrapped
 * blob on disk that KEK may be the one that sealed it.
 *
 * A working Keystore over a bare blob still reads that blob as the key it is. Without that, one
 * launch whose Keystore failed would mint a plaintext key, deliver it to the Mac, and leave every
 * later launch unable to read it back, orphaning the Mac's store. The next install rewraps it.
 *
 * When the Keystore stays unusable, the result depends on what is on disk. With no blob, or a
 * bare one, the key is (or already was) kept unwrapped, the documented [IdentityKeyWrapper]
 * fallback. With a wrapped blob it **fails closed**: falling back to plaintext there would let a
 * restore write the key over the wrapped blob unencrypted, so the vault refuses to read or write
 * until a later launch finds the Keystore working again, or until the blob is deleted (Settings
 * "erase everything"), at which point [AndroidStoreKeyVault] selects again with nothing sealed.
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
): KeyWrapper {
    val bareBlob = blobLength == STORE_KEY_LEN.toLong()
    val nothingSealed = blobLength == null || bareBlob
    return runCatching { keystoreWrapper(false) }
        .recoverCatching { cause -> if (nothingSealed) keystoreWrapper(true) else throw cause }
        .map { keystore -> if (bareBlob) BareBlobReadingWrapper(keystore) else keystore }
        .getOrElse { cause ->
            if (nothingSealed) {
                onFallback(cause)
                IdentityKeyWrapper
            } else {
                RefusingKeyWrapper(cause)
            }
        }
}

/**
 * The Keystore wrapper over a blob the old unwrapped fallback wrote: a bare 32-byte blob is read
 * as the key itself, and everything written from here on is wrapped.
 *
 * Arguments:
 *     keystore: The proven Keystore wrapper.
 */
private class BareBlobReadingWrapper(private val keystore: KeyWrapper) : KeyWrapper {
    override fun wrap(plaintext: ByteArray): ByteArray = keystore.wrap(plaintext)

    override fun unwrap(blob: ByteArray): ByteArray {
        val bare = blob.size == STORE_KEY_LEN
        return if (bare) blob.copyOf() else keystore.unwrap(blob)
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
 * A [KeyVault] whose real vault is built on its first key operation, on [ioDispatcher], so the
 * Keystore work behind [AndroidStoreKeyVault] never runs on the thread that asked for the vault.
 *
 * The built vault is kept, because it is the one mutex every write to the blob goes through, and
 * a second vault beside it would let two writers race on the same file. The one exception is a
 * vault [rebuildWhen] says is stale, such as one that refused a blob which has since been erased.
 *
 * Arguments:
 *     ioDispatcher: Where the build, and the [rebuildWhen] check before each operation, run.
 *     rebuildWhen: True when the vault built last must be replaced before the next operation.
 *         Only asked once a vault exists.
 *     create: Builds the real vault. Run once, again after it throws, and again whenever
 *         [rebuildWhen] says so.
 */
internal class DeferredKeyVault(
    private val ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
    private val rebuildWhen: () -> Boolean = { false },
    private val create: () -> KeyVault,
) : KeyVault {
    // Guarded by the monitor below, so two first callers cannot each build a vault.
    private var delegate: KeyVault? = null

    private suspend fun vault(): KeyVault =
        withContext(ioDispatcher) {
            synchronized(this@DeferredKeyVault) {
                delegate?.takeUnless { rebuildWhen() } ?: create().also { delegate = it }
            }
        }

    override suspend fun loadOrCreateStoreKey(): ByteArray = vault().loadOrCreateStoreKey()

    override suspend fun install(key: ByteArray) = vault().install(key)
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
     * That holds for a Keystore that fails outright with a wrapped blob on disk too: the vault
     * refuses both directions while the blob is there (see [selectStoreKeyWrapper]), and once it
     * is deleted the next key operation selects a wrapper again, in the same process.
     */
    const val BLOB_FILE = "store-key.enc"

    private const val TAG = "StoreKeyVault"
    private const val KEK_ALIAS = "sotto_store_key_kek"
    private const val KEYSTORE = "AndroidKeyStore"
    private val PROBE = "sotto-store-key-probe".toByteArray()

    @Volatile private var instance: KeyVault? = null

    // Whether the vault built last chose RefusingKeyWrapper. Written only inside a build, which
    // DeferredKeyVault serializes, and read by its rebuild check under the same lock.
    @Volatile private var refused = false

    /**
     * The process-wide vault. Cheap to call from a ViewModel factory on the main thread: the
     * Keystore work (loading or minting the KEK, and the round trip that proves it) runs on the
     * first key operation, off the main thread, rather than here.
     */
    fun forContext(context: Context): KeyVault =
        instance ?: synchronized(this) {
            instance ?: context.applicationContext.let { app ->
                val file = File(app.filesDir, BLOB_FILE)
                var swept = false
                DeferredKeyVault(
                    // A refusing vault is rebuilt once its blob is gone, so an erase lifts the
                    // refusal now rather than at the next launch. A working vault never is.
                    rebuildWhen = { refused && !file.exists() },
                ) {
                    // Once per process, before the first vault exists: a rebuild could otherwise
                    // delete a temp file a live write had just created.
                    if (!swept) {
                        sweepLeftoverTemps(app.filesDir)
                        swept = true
                    }
                    build(file)
                }
            }.also { instance = it }
        }

    // The #363 vault left a zero-byte temp file behind on every refused wrap. Nothing in this
    // process has written one yet when this runs, so any that are here are leftovers.
    private fun sweepLeftoverTemps(dir: File) {
        dir.listFiles { f -> f.name.startsWith(TEMP_PREFIX) && f.name.endsWith(TEMP_SUFFIX) }
            ?.forEach(File::delete)
    }

    private fun build(file: File): KeyVault {
        val wrapper =
            selectStoreKeyWrapper(
                blobLength = file.takeIf { it.exists() }?.length(),
                onFallback = { Log.w(TAG, "Keystore unavailable; storing the store key unwrapped", it) },
            ) { reset -> keystoreWrapper(reset) }
        refused = wrapper is RefusingKeyWrapper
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
