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
import java.io.FileOutputStream
import java.security.KeyStore
import java.security.SecureRandom
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey

/** The store-encryption key's only valid length, in bytes, wherever it is held or carried. */
const val STORE_KEY_LEN = 32

// The name a key write is staged under before it is renamed over the blob.
private const val TEMP_PREFIX = "store-key"

// What every staged blob write ends in, so a sweep can find the ones a crash left behind.
private const val TEMP_SUFFIX = ".tmp"

/**
 * Replace [file] with [contents] atomically: staged in a temp file beside it, synced to disk, then
 * renamed over it. A crash or a power cut leaves the old blob or the new one, never an empty one,
 * which matters most for the store key, whose blob is the phone's only copy.
 *
 * Arguments:
 *     file: The blob to replace. Its directory is created if missing.
 *     tempPrefix: The staged file's name prefix, the one [sweepTempFiles] is given.
 *     contents: The bytes to persist, already sealed, so a wrapper that refuses has thrown before
 *         anything touches the disk. A failed write deletes its temp file rather than stranding it.
 */
internal fun writeAtomically(
    file: File,
    tempPrefix: String,
    contents: ByteArray,
) {
    // The temp file must live in the SAME directory as the target so the rename is an atomic
    // same-filesystem move. A null parent would put the temp in the system temp dir and the
    // cross-filesystem rename could fail, so the invariant is explicit here.
    val dir = requireNotNull(file.parentFile) { "${file.name} must have a parent directory" }
    dir.mkdirs()
    val temp = File.createTempFile(tempPrefix, TEMP_SUFFIX, dir)
    runCatching {
        FileOutputStream(temp).use { out ->
            out.write(contents)
            // Without the sync the rename can reach the disk before the data does, and a power cut
            // then leaves a zero-length blob where the old one was.
            out.fd.sync()
        }
        check(temp.renameTo(file)) { "could not move the new ${file.name} into place" }
    }
        .onFailure { temp.delete() }
        .getOrThrow()
}

/**
 * Delete the temp files an interrupted [writeAtomically] left in [dir]. Only safe before anything
 * in this process has started a write under [tempPrefix], or it could take a live write's file.
 *
 * Arguments:
 *     dir: The directory the blobs live in.
 *     tempPrefix: The prefix the writes were staged under.
 */
internal fun sweepTempFiles(
    dir: File,
    tempPrefix: String,
) {
    dir.listFiles { f -> f.name.startsWith(tempPrefix) && f.name.endsWith(TEMP_SUFFIX) }?.forEach(File::delete)
}

/**
 * The Android Keystore key-encryption keys that seal the phone's at-rest blobs (the store key here,
 * the voiceprint in `voice/enroll`). One builder, so every KEK carries the caller-nonce flag
 * [AesGcmKeyWrapper] needs: without it every wrap fails on a real phone while the JVM tests, on a
 * software key, pass (#371), and a second hand-rolled copy is how that slips back in.
 */
internal object AndroidKeystoreKek {
    private const val KEYSTORE = "AndroidKeyStore"
    private val PROBE = "sotto-kek-probe".toByteArray()

    /**
     * A wrapper over the KEK named [alias], proven by a round trip rather than trusted, because the
     * Keystore hands back a KEK it will later refuse to encrypt with: the refusal only surfaces on
     * the first wrap.
     *
     * Arguments:
     *     alias: The KEK's Keystore alias.
     *     reset: Delete the KEK first so a fresh one is minted. Only for a KEK nothing was sealed
     *         under, since whatever it sealed is unreadable once it is gone.
     */
    fun provenWrapper(
        alias: String,
        reset: Boolean,
    ): KeyWrapper {
        if (reset) keystore().deleteEntry(alias)
        val wrapper = AesGcmKeyWrapper(loadOrCreate(alias))
        check(wrapper.unwrap(wrapper.wrap(PROBE)).contentEquals(PROBE)) { "the $alias KEK failed a round trip" }
        return wrapper
    }

    private fun keystore(): KeyStore = KeyStore.getInstance(KEYSTORE).apply { load(null) }

    private fun loadOrCreate(alias: String): SecretKey {
        (keystore().getEntry(alias, null) as? KeyStore.SecretKeyEntry)?.let { return it.secretKey }
        val generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, KEYSTORE)
        generator.init(
            KeyGenParameterSpec.Builder(alias, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                // AesGcmKeyWrapper supplies its own random 96-bit nonce per wrap, and the
                // Keystore's default randomized-IV mode refuses a caller nonce
                // (CALLER_NONCE_PROHIBITED).
                .setRandomizedEncryptionRequired(false)
                .build(),
        )
        return generator.generateKey()
    }
}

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
     * Return the stored key, or null when none exists yet. Unlike [loadOrCreateStoreKey] this
     * never generates or writes anything, so a comparison (is the key still the one the Mac
     * refused?) cannot mint a key into a vault the owner just erased. An implementation that
     * cannot read without creating keeps the default, which reports no key.
     */
    suspend fun peekStoreKey(): ByteArray? = null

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

    /**
     * Return the pending key of an unfinished rotation, or null when there is none. Never creates
     * anything. The default reports no pending key.
     */
    suspend fun peekPendingKey(): ByteArray? = null

    /**
     * Start a rotation: generate a fresh random 32-byte key and keep it beside the active key,
     * sealed exactly like it. The active key is not touched, so the Mac's data stays readable
     * until the Mac confirms the new key ([promotePending]). Refused when there is no active key
     * (rotation never mints the first key) or a pending key already exists (an unresolved
     * rotation is resolved or discarded first, never overwritten).
     *
     * Returns the pending key. The caller wipes it when done.
     */
    suspend fun beginRotation(): ByteArray = throw UnsupportedOperationException("this vault cannot rotate")

    /**
     * Make the pending key the active one in one atomic step: a crash leaves the old active key
     * with its pending key, or the new active key with no pending key, never neither. Refused
     * when nothing is pending.
     */
    suspend fun promotePending(): Unit = throw UnsupportedOperationException("this vault cannot rotate")

    /** Drop the pending key. The active key is untouched. A no-op when nothing is pending. */
    suspend fun discardPending() {}
}

/**
 * A [KeyVault] that persists the store key as a [KeyWrapper]-sealed blob in one app-private
 * file. Generation is once and atomic under a mutex, so two concurrent first-callers agree
 * on one key. The wrapper is the platform Keystore in production (see [AndroidStoreKeyVault])
 * and a plain AES key in tests.
 */
@Suppress("LongParameterList") // seams for the file, wrapper, rename and lock
class WrappedFileKeyVault(
    private val file: File,
    private val wrapper: KeyWrapper,
    private val random: SecureRandom = SecureRandom(),
    private val ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
    // Where a rotation's pending key waits. Beside the active blob so the promote is a same-directory
    // rename, which the filesystem makes atomic.
    private val pendingFile: File = File(file.path + PENDING_SUFFIX),
    // The promote's one atomic step. A seam so a test can fail it.
    private val rename: (from: File, to: File) -> Boolean = { from, to -> from.renameTo(to) },
    private val mutex: Mutex = Mutex(),
) : KeyVault {
    override suspend fun loadOrCreateStoreKey(): ByteArray =
        withContext(ioDispatcher) {
            mutex.withLock {
                readExisting() ?: generateAndPersist()
            }
        }

    override suspend fun peekStoreKey(): ByteArray? =
        withContext(ioDispatcher) {
            mutex.withLock { readExisting() }
        }

    override suspend fun peekPendingKey(): ByteArray? =
        withContext(ioDispatcher) {
            mutex.withLock { readExisting(pendingFile) }
        }

    override suspend fun beginRotation(): ByteArray =
        withContext(ioDispatcher) {
            mutex.withLock {
                // Read first so an unreadable active key refuses, and a rotation never starts on
                // a phone that has no key to rotate away from.
                checkNotNull(readExisting(file)) { "there is no store key to rotate" }.fill(0)
                check(!pendingFile.exists()) { "a rotation is already pending" }
                val key = ByteArray(STORE_KEY_LEN).also(random::nextBytes)
                runCatching { writeAtomically(pendingFile, TEMP_PREFIX, wrapper.wrap(key)) }
                    .onFailure { key.fill(0) }
                    .getOrThrow()
                key
            }
        }

    override suspend fun promotePending() {
        withContext(ioDispatcher) {
            mutex.withLock {
                // Proves the pending blob opens before it replaces the only readable key.
                checkNotNull(readExisting(pendingFile)) { "there is no pending store key" }.fill(0)
                check(rename(pendingFile, file)) { "could not make the pending store key active" }
            }
        }
    }

    override suspend fun discardPending() {
        withContext(ioDispatcher) { mutex.withLock { pendingFile.delete() } }
    }

    private fun readExisting(source: File = file): ByteArray? {
        if (!source.exists()) return null
        val key =
            runCatching { wrapper.unwrap(source.readBytes()) }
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

    private companion object {
        const val PENDING_SUFFIX = ".pending"
    }

    override suspend fun install(key: ByteArray) {
        require(key.size == STORE_KEY_LEN) { "the store key must be exactly $STORE_KEY_LEN bytes" }
        // Under the same mutex as generation: a restore landing while a first turn is minting
        // a key must not leave the file holding one key and the caller holding another. The
        // array is used in place: nothing keeps it past the write, so a copy would only be one
        // more unwiped key in the heap after the caller wipes its own.
        withContext(ioDispatcher) { mutex.withLock { persist(key) } }
    }

    private fun generateAndPersist(): ByteArray = persist(ByteArray(STORE_KEY_LEN).also(random::nextBytes))

    private fun persist(key: ByteArray): ByteArray {
        // Sealed before the temp file exists, so a refused wrap (the Keystore can refuse
        // outright) leaves nothing behind in the app's files dir.
        writeAtomically(file, TEMP_PREFIX, wrapper.wrap(key))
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
 * restore write the key over the wrapped blob unencrypted, so the vault refuses to read or write.
 * [AndroidStoreKeyVault] selects again before every key operation while it refuses, so the
 * refusal lifts as soon as the Keystore answers again, or once the blob is deleted (Settings
 * "erase everything") and nothing is sealed any more.
 *
 * Arguments:
 *     blobLength: The store-key blob's size in bytes, or null when there is none.
 *     pendingLength: The pending (rotation) blob's size, or null. A pending blob that is not bare is
 *         sealed under the KEK too, so it counts as something sealed: a KEK reset would destroy a
 *         key the Mac may already hold, and the plaintext fallback could not read it.
 *     onFallback: Told why the Keystore was given up on, for the log.
 *     keystoreWrapper: Builds a proven Keystore wrapper, deleting the KEK first when `reset`.
 */
internal fun selectStoreKeyWrapper(
    blobLength: Long?,
    pendingLength: Long? = null,
    onFallback: (Throwable) -> Unit = {},
    keystoreWrapper: (reset: Boolean) -> KeyWrapper,
): KeyWrapper {
    val bareBlob = blobLength == STORE_KEY_LEN.toLong()
    val pendingSealed = pendingLength != null && pendingLength != STORE_KEY_LEN.toLong()
    val nothingSealed = (blobLength == null || bareBlob) && !pendingSealed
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
 * vault [rebuildWhen] says is stale, such as one that refuses every operation and so never writes.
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

    override suspend fun peekStoreKey(): ByteArray? = vault().peekStoreKey()

    override suspend fun install(key: ByteArray) = vault().install(key)

    override suspend fun peekPendingKey(): ByteArray? = vault().peekPendingKey()

    override suspend fun beginRotation(): ByteArray = vault().beginRotation()

    override suspend fun promotePending() = vault().promotePending()

    override suspend fun discardPending() = vault().discardPending()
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
     * refuses both directions while the blob is there (see [selectStoreKeyWrapper]), and every
     * key operation selects a wrapper again, so the refusal lifts in the same process once the
     * Keystore answers or the blob is deleted.
     */
    const val BLOB_FILE = "store-key.enc"

    /**
     * The pending key of a rotation in flight, sealed like [BLOB_FILE] and beside it so the
     * promote is one atomic rename. The erase path deletes it too.
     */
    const val PENDING_BLOB_FILE = "$BLOB_FILE.pending"

    /**
     * The one lock every write to the blobs takes, shared by each vault built and by the erase, so
     * an erase cannot interleave with a promote.
     */
    val fileMutex = Mutex()

    private const val TAG = "StoreKeyVault"
    private const val KEK_ALIAS = "sotto_store_key_kek"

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
                    // A refusing vault holds nothing and never writes, so it is rebuilt before
                    // every operation: a Keystore that failed once (a transient error, an erased
                    // blob) is not left refusing until the process dies, which the foreground
                    // services can put off for days. A working vault is never rebuilt.
                    rebuildWhen = { refused },
                ) {
                    // Once per process, before the first vault exists: a rebuild could otherwise
                    // delete a temp file a live write had just created. The #363 vault left a
                    // zero-byte temp file behind on every refused wrap, so any here are leftovers.
                    if (!swept) {
                        sweepTempFiles(app.filesDir, TEMP_PREFIX)
                        swept = true
                    }
                    build(file)
                }
            }.also { instance = it }
        }

    private fun build(file: File): KeyVault {
        val wrapper =
            selectStoreKeyWrapper(
                blobLength = file.takeIf { it.exists() }?.length(),
                pendingLength = pendingFile(file).takeIf { it.exists() }?.length(),
                onFallback = { Log.w(TAG, "Keystore unavailable; storing the store key unwrapped", it) },
            ) { reset -> AndroidKeystoreKek.provenWrapper(KEK_ALIAS, reset) }
        refused = wrapper is RefusingKeyWrapper
        return WrappedFileKeyVault(file, wrapper, pendingFile = pendingFile(file), mutex = fileMutex)
    }

    private fun pendingFile(file: File): File = File(file.parentFile, PENDING_BLOB_FILE)
}
