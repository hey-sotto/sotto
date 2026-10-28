// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.enroll

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Log
import com.doyledit.sotto.storekey.AesGcmKeyWrapper
import com.doyledit.sotto.storekey.IdentityKeyWrapper
import com.doyledit.sotto.storekey.KeyWrapper
import java.io.File
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.security.KeyStore
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey

// The name a voiceprint write is staged under before it is renamed over the blob.
private const val TEMP_PREFIX = "voiceprint"
private const val TEMP_SUFFIX = ".tmp"

/**
 * The phone's protected store for the enrolled voiceprint (issue #390). A voiceprint is
 * biometric-adjacent, so it is sealed at rest with the same [KeyWrapper] scheme the store key
 * uses (a hardware-backed Keystore KEK wraps an AES-GCM blob) rather than sitting in plaintext.
 * It never leaves the phone: unlike the store key, nothing is delivered to the Mac.
 */
interface VoiceprintVault {
    /**
     * The enrolled voiceprint set (the owner's clean utterance embeddings plus augmented variants,
     * scored max-cosine at the gate), or null when none is enrolled or it failed to open.
     */
    fun load(): Array<FloatArray>?

    /** Persist [set], replacing any earlier one. */
    fun save(set: Array<FloatArray>)

    /** Forget the enrolled voiceprint (the erase-everything and re-enroll paths). */
    fun clear()
}

/**
 * A [VoiceprintVault] that seals the voiceprint into one app-private file via [wrapper]. The
 * float vector is serialized little-endian and the write is atomic (temp-then-rename) so a
 * crash mid-save cannot leave a half-written voiceprint. A blob that cannot be opened (a rotated
 * Keystore, a truncated file) reads as "not enrolled" rather than throwing: the cost is only a
 * re-enrollment, and the wake word still works without a voiceprint.
 *
 * Arguments:
 *     file: The blob's path in app-private storage.
 *     wrapper: Seals and opens the blob (a Keystore KEK in production, a plain key in tests).
 */
class WrappedFileVoiceprintVault(
    private val file: File,
    private val wrapper: KeyWrapper,
) : VoiceprintVault {
    override fun load(): Array<FloatArray>? {
        if (!file.exists()) return null
        return runCatching { deserialize(wrapper.unwrap(file.readBytes())) }
            .getOrElse {
                Log.w(TAG, "voiceprint could not be opened; treating as not enrolled", it)
                null
            }
    }

    override fun save(set: Array<FloatArray>) {
        require(set.isNotEmpty() && set[0].isNotEmpty()) { "refusing to persist an empty voiceprint set" }
        val dim = set[0].size
        require(set.all { it.size == dim }) { "voiceprint set members differ in length" }
        val dir = requireNotNull(file.parentFile) { "the voiceprint file must have a parent directory" }
        dir.mkdirs()
        val temp = File.createTempFile(TEMP_PREFIX, TEMP_SUFFIX, dir)
        runCatching {
            temp.writeBytes(wrapper.wrap(serialize(set)))
            check(temp.renameTo(file)) { "could not move the new voiceprint into place" }
        }
            // A refused wrap (the Keystore can refuse outright) must not strand a zero-byte temp
            // file per attempt in the app's files dir.
            .onFailure { temp.delete() }
            .getOrThrow()
    }

    override fun clear() {
        file.delete()
    }

    // Format VPS1: magic, int32 count, int32 dim, then count*dim little-endian float32. A blob with
    // no magic (an older single-voiceprint file) fails the check and reads as not-enrolled.
    private fun serialize(set: Array<FloatArray>): ByteArray {
        val dim = set[0].size
        val buffer =
            ByteBuffer.allocate(MAGIC.size + 8 + set.size * dim * Float.SIZE_BYTES).order(ByteOrder.LITTLE_ENDIAN)
        buffer.put(MAGIC)
        buffer.putInt(set.size)
        buffer.putInt(dim)
        set.forEach { row -> row.forEach { buffer.putFloat(it) } }
        return buffer.array()
    }

    private fun deserialize(bytes: ByteArray): Array<FloatArray> {
        val buffer = ByteBuffer.wrap(bytes).order(ByteOrder.LITTLE_ENDIAN)
        val magic = ByteArray(MAGIC.size).also { buffer.get(it) }
        require(magic.contentEquals(MAGIC)) { "not a VPS1 voiceprint" }
        val count = buffer.int
        val dim = buffer.int
        require(count in 1..MAX_SET && dim in 1..MAX_DIM) { "implausible voiceprint header" }
        return Array(count) { FloatArray(dim).also { row -> for (i in row.indices) row[i] = buffer.float } }
    }

    private companion object {
        const val TAG = "SottoVoiceprint"
        val MAGIC = byteArrayOf('V'.code.toByte(), 'P'.code.toByte(), 'S'.code.toByte(), '1'.code.toByte())
        const val MAX_SET = 256
        const val MAX_DIM = 4_096
    }
}

/**
 * Builds the production [VoiceprintVault]: a hardware-backed AES-256-GCM key-encryption key in
 * the `AndroidKeyStore` wraps the voiceprint blob under the app's private files dir, falling
 * back to an unwrapped blob when the Keystore is unusable (some emulators, a wiped keystore),
 * mirroring the store key's own fallback in `storekey/`.
 */
object AndroidVoiceprintVault {
    /** The sealed voiceprint blob, public so the erase-everything path can delete it. */
    const val BLOB_FILE = "voiceprint.enc"

    private const val TAG = "SottoVoiceprint"
    private const val KEK_ALIAS = "sotto_voiceprint_kek"
    private const val KEYSTORE = "AndroidKeyStore"

    /** A tiny value round-tripped to prove the wrapper actually works before it is trusted. */
    private val PROBE = byteArrayOf(0x53, 0x6f, 0x74, 0x74, 0x6f)

    @Volatile private var instance: VoiceprintVault? = null

    fun forContext(context: Context): VoiceprintVault =
        instance ?: synchronized(this) {
            instance ?: build(context.applicationContext).also { instance = it }
        }

    private fun build(app: Context): VoiceprintVault {
        // Before the first vault exists, so no live write in this process can own a temp file yet.
        sweepLeftoverTemps(app.filesDir)
        val file = File(app.filesDir, BLOB_FILE)
        return WrappedFileVoiceprintVault(file, usableWrapper())
    }

    // A voiceprint KEK that refused the caller nonce left a zero-byte temp file behind on every
    // save. Nothing in this process has written one yet when this runs, so any here are leftovers.
    private fun sweepLeftoverTemps(dir: File) {
        dir.listFiles { f -> f.name.startsWith(TEMP_PREFIX) && f.name.endsWith(TEMP_SUFFIX) }
            ?.forEach(File::delete)
    }

    // A Keystore-backed wrapper proven to round-trip. AesGcmKeyWrapper supplies its own random
    // nonce, so the KEK must permit a caller-provided IV; a KEK left by an older build without that
    // (its wrap throws "Caller-provided IV not permitted") is deleted and regenerated once. If the
    // Keystore is unusable entirely, the voiceprint is stored unwrapped, mirroring the store key's
    // fallback (acceptable for a casual on-device gate that never leaves the phone).
    private fun usableWrapper(): KeyWrapper =
        runCatching { keystoreWrapper(reset = false) }
            .recoverCatching { keystoreWrapper(reset = true) }
            .getOrElse {
                Log.w(TAG, "Keystore unusable for the voiceprint; storing it unwrapped", it)
                IdentityKeyWrapper
            }

    private fun keystoreWrapper(reset: Boolean): KeyWrapper {
        if (reset) deleteKek()
        val wrapper = AesGcmKeyWrapper(loadOrCreateKek())
        check(wrapper.unwrap(wrapper.wrap(PROBE)).contentEquals(PROBE)) { "wrapper round-trip failed" }
        return wrapper
    }

    private fun deleteKek() {
        runCatching { KeyStore.getInstance(KEYSTORE).apply { load(null) }.deleteEntry(KEK_ALIAS) }
            .onFailure { Log.w(TAG, "could not delete the stale voiceprint KEK", it) }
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
                // AesGcmKeyWrapper provides its own random 96-bit nonce per wrap, so the Keystore
                // must allow a caller-provided IV; the default randomized-IV mode forbids it and
                // throws "Caller-provided IV not permitted" on encrypt.
                .setRandomizedEncryptionRequired(false)
                .build(),
        )
        return generator.generateKey()
    }
}
