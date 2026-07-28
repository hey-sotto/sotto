// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.storekey

import java.security.SecureRandom
import javax.crypto.Cipher
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/**
 * Reversibly seals a small secret (the 32-byte store key) at rest on the phone. The
 * store key must be recoverable to send to the Mac, so it cannot be a non-exportable
 * Keystore key. Instead a key-encryption key wraps it and the wrapped blob is persisted.
 */
interface KeyWrapper {
    /** Seal [plaintext], returning an opaque blob to persist. */
    fun wrap(plaintext: ByteArray): ByteArray

    /** Open a blob produced by [wrap], returning the original plaintext. */
    fun unwrap(blob: ByteArray): ByteArray
}

/**
 * AES-256-GCM wrapper over a key-encryption key [kek]. The blob is `nonce || ciphertext ||
 * tag`. GCM authenticates, so a wrong [kek] or a tampered blob throws on [unwrap] rather
 * than returning garbage. [kek] is supplied by the platform Keystore in production and by
 * a plain in-memory key in tests, so this class carries no Android dependency.
 */
class AesGcmKeyWrapper(
    private val kek: SecretKey,
    private val random: SecureRandom = SecureRandom(),
) : KeyWrapper {
    override fun wrap(plaintext: ByteArray): ByteArray {
        val nonce = ByteArray(NONCE_LEN).also(random::nextBytes)
        val cipher = Cipher.getInstance(TRANSFORM)
        cipher.init(Cipher.ENCRYPT_MODE, kek, GCMParameterSpec(TAG_BITS, nonce))
        return nonce + cipher.doFinal(plaintext)
    }

    override fun unwrap(blob: ByteArray): ByteArray {
        require(blob.size > NONCE_LEN) { "wrapped blob is too short to contain a nonce" }
        val nonce = blob.copyOfRange(0, NONCE_LEN)
        val body = blob.copyOfRange(NONCE_LEN, blob.size)
        val cipher = Cipher.getInstance(TRANSFORM)
        cipher.init(Cipher.DECRYPT_MODE, kek, GCMParameterSpec(TAG_BITS, nonce))
        return cipher.doFinal(body)
    }

    private companion object {
        const val TRANSFORM = "AES/GCM/NoPadding"
        const val NONCE_LEN = 12
        const val TAG_BITS = 128
    }
}

/**
 * A no-op wrapper used only as the fallback when the platform Keystore is unusable, so the
 * store key is persisted unwrapped in app-private storage. This mirrors the documented
 * `node.key` 0600 fallback for the iroh identity key (threat-model.md).
 */
object IdentityKeyWrapper : KeyWrapper {
    override fun wrap(plaintext: ByteArray): ByteArray = plaintext

    override fun unwrap(blob: ByteArray): ByteArray = blob
}
