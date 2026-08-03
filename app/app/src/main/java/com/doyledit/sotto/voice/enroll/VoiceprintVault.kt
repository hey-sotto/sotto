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

/**
 * The phone's protected store for the enrolled voiceprint (issue #390). A voiceprint is
 * biometric-adjacent, so it is sealed at rest with the same [KeyWrapper] scheme the store key
 * uses (a hardware-backed Keystore KEK wraps an AES-GCM blob) rather than sitting in plaintext.
 * It never leaves the phone: unlike the store key, nothing is delivered to the Mac.
 */
interface VoiceprintVault {
    /** The enrolled voiceprint, or null when none has been enrolled (or it failed to open). */
    fun load(): FloatArray?

    /** Persist [voiceprint], replacing any earlier one. */
    fun save(voiceprint: FloatArray)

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
    override fun load(): FloatArray? {
        if (!file.exists()) return null
        return runCatching { deserialize(wrapper.unwrap(file.readBytes())) }
            .getOrElse {
                Log.w(TAG, "voiceprint could not be opened; treating as not enrolled", it)
                null
            }
    }

    override fun save(voiceprint: FloatArray) {
        require(voiceprint.isNotEmpty()) { "refusing to persist an empty voiceprint" }
        val dir = requireNotNull(file.parentFile) { "the voiceprint file must have a parent directory" }
        dir.mkdirs()
        val temp = File.createTempFile("voiceprint", ".tmp", dir)
        temp.writeBytes(wrapper.wrap(serialize(voiceprint)))
        check(temp.renameTo(file)) { "could not move the new voiceprint into place" }
    }

    override fun clear() {
        file.delete()
    }

    private fun serialize(voiceprint: FloatArray): ByteArray {
        val buffer = ByteBuffer.allocate(voiceprint.size * Float.SIZE_BYTES).order(ByteOrder.LITTLE_ENDIAN)
        buffer.asFloatBuffer().put(voiceprint)
        return buffer.array()
    }

    private fun deserialize(bytes: ByteArray): FloatArray {
        val floats = FloatArray(bytes.size / Float.SIZE_BYTES)
        ByteBuffer.wrap(bytes).order(ByteOrder.LITTLE_ENDIAN).asFloatBuffer().get(floats)
        return floats
    }

    private companion object {
        const val TAG = "SottoVoiceprint"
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

    @Volatile private var instance: VoiceprintVault? = null

    fun forContext(context: Context): VoiceprintVault =
        instance ?: synchronized(this) {
            instance ?: build(context.applicationContext).also { instance = it }
        }

    private fun build(app: Context): VoiceprintVault {
        val file = File(app.filesDir, BLOB_FILE)
        val wrapper =
            runCatching { AesGcmKeyWrapper(loadOrCreateKek()) as KeyWrapper }
                .getOrElse {
                    Log.w(TAG, "Keystore unavailable; storing the voiceprint unwrapped", it)
                    IdentityKeyWrapper
                }
        return WrappedFileVoiceprintVault(file, wrapper)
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
                .build(),
        )
        return generator.generateKey()
    }
}
