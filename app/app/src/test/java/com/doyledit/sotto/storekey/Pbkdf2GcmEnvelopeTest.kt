// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.storekey

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.Base64
import javax.crypto.Cipher
import javax.crypto.SecretKeyFactory
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.PBEKeySpec
import javax.crypto.spec.SecretKeySpec

/**
 * The passphrase-sealed backup envelope (issue #371).
 *
 * The envelope is the only artifact of the store key that ever leaves the phone, so the rules
 * under test are the ones a user's data depends on: it round-trips, it never carries the raw
 * key, a wrong passphrase or a tampered byte fails loud rather than yielding a plausible key,
 * and the header the derivation depends on is authenticated so it cannot be downgraded.
 */
class Pbkdf2GcmEnvelopeTest {
    // A deliberately cheap work factor: these tests exercise the format, not the cost.
    private val codec = Pbkdf2GcmEnvelope(iterations = 1_000)
    private val key = ByteArray(32) { it.toByte() }
    private val passphrase = "correct horse battery staple"

    private fun opened(
        envelope: String,
        pass: String = passphrase,
    ): OpenedEnvelope = codec.open(envelope, pass)

    @Test
    fun sealAndOpenRoundTripTheKey() {
        val result = opened(codec.seal(key, passphrase))

        assertTrue(result is OpenedEnvelope.Opened)
        assertArrayEquals(key, (result as OpenedEnvelope.Opened).key)
    }

    @Test
    fun theEnvelopeNeverCarriesTheRawKey() {
        val envelope = codec.seal(key, passphrase)

        assertFalse("no raw base64 of the key", envelope.contains(Base64.getEncoder().encodeToString(key)))
        val bytes = envelope.toByteArray()
        val window = bytes.toList().windowed(key.size)
        assertFalse("no raw key bytes anywhere in the file", window.any { it.toByteArray().contentEquals(key) })
    }

    @Test
    fun twoSealsOfOneKeyDifferSoNeitherSaltNorNonceRepeats() {
        assertNotEquals(codec.seal(key, passphrase), codec.seal(key, passphrase))
    }

    @Test
    fun aWrongPassphraseFailsRatherThanReturningGarbage() {
        val result = opened(codec.seal(key, passphrase), pass = "correct horse battery stapl")

        assertEquals(OpenedEnvelope.Failed(RestoreFailure.WRONG_PASSPHRASE), result)
    }

    @Test
    fun aTamperedCiphertextFails() {
        val envelope = codec.seal(key, passphrase)
        val fields = envelope.split(":")
        val sealed = Base64.getDecoder().decode(fields.last())
        sealed[sealed.size - 1] = (sealed[sealed.size - 1] + 1).toByte()
        val tampered = fields.dropLast(1).joinToString(":") + ":" + Base64.getEncoder().encodeToString(sealed)

        assertEquals(OpenedEnvelope.Failed(RestoreFailure.WRONG_PASSPHRASE), opened(tampered))
    }

    @Test
    fun theHeaderIsAuthenticatedSoTheWorkFactorCannotBeDowngraded() {
        // The iteration count is a plaintext field the reader has to trust to re-derive the KEK.
        // It is bound as GCM associated data, so editing it fails authentication instead of
        // sending the reader down a cheaper derivation.
        val fields = codec.seal(key, passphrase).split(":")
        val downgraded = (fields.subList(0, 4) + "1" + fields[5]).joinToString(":")

        assertEquals(OpenedEnvelope.Failed(RestoreFailure.WRONG_PASSPHRASE), opened(downgraded))
    }

    @Test
    fun somethingThatIsNotABackupFileIsRejectedAsSuch() {
        for (text in listOf("", "   ", "hello", "sotto:storekey-backup:v1:only-three", "a:b:c:d:e:f")) {
            assertEquals(text, OpenedEnvelope.Failed(RestoreFailure.NOT_A_BACKUP), opened(text))
        }
    }

    @Test
    fun aNewerEnvelopeVersionSaysSoRatherThanReadingItWrong() {
        val fields = codec.seal(key, passphrase).split(":").toMutableList()
        fields[2] = "v2"

        assertEquals(OpenedEnvelope.Failed(RestoreFailure.UNSUPPORTED_VERSION), opened(fields.joinToString(":")))
    }

    @Test
    fun aNewerVersionWithADifferentLayoutStillSaysItIsNewer() {
        // A later format may well add a field; it must not read as "not a backup at all".
        val newer = "sotto:storekey-backup:v2:alg:c2FsdA==:600000:c2VhbGVk"

        assertEquals(OpenedEnvelope.Failed(RestoreFailure.UNSUPPORTED_VERSION), opened(newer))
    }

    @Test
    fun aCodecCannotSealWithAWorkFactorItWouldRefuseToOpen() {
        for (iterations in listOf(0, 5_000_001)) {
            assertThrows(IllegalArgumentException::class.java) { Pbkdf2GcmEnvelope(iterations = iterations) }
        }
    }

    @Test
    fun anAbsurdWorkFactorIsRefusedBeforeAnyDerivationRuns() {
        // A hostile file must not be able to pin the phone's CPU for minutes, and a
        // non-positive count is not a file this codec ever wrote.
        val fields = codec.seal(key, passphrase).split(":")
        for (iterations in listOf("0", "-1", "999999999", "not-a-number")) {
            val edited = (fields.subList(0, 4) + iterations + fields[5]).joinToString(":")
            assertEquals(iterations, OpenedEnvelope.Failed(RestoreFailure.NOT_A_BACKUP), opened(edited))
        }
    }

    @Test
    fun surroundingWhitespaceIsToleratedSinceAFileCarriesATrailingNewline() {
        val result = opened("\n  ${codec.seal(key, passphrase)}  \n")

        assertTrue(result is OpenedEnvelope.Opened)
    }

    @Test
    fun aPayloadThatIsNotAThirtyTwoByteKeyIsRefused() {
        val result = opened(codec.seal(ByteArray(16), passphrase))

        assertEquals(OpenedEnvelope.Failed(RestoreFailure.NOT_A_STORE_KEY), result)
    }

    @Test
    fun anEnvelopeBuiltByHandFromTheDocumentedFormatOpens() {
        // Reassembling the format from its written definition (PBKDF2-HMAC-SHA256 over the ASCII
        // hex of the passphrase's UTF-8 bytes, AES-256-GCM with the header as associated data,
        // `nonce || ciphertext || tag`) pins the on-disk layout against something other than
        // this class's own seal, so a change that breaks every existing backup file cannot pass.
        // A non-ASCII passphrase is used on purpose: the hex transport encoding is what keeps
        // the derivation identical whatever a platform's char-to-byte conversion does.
        val pass = "pässwörd on a rainy afternoon"
        val salt = ByteArray(16) { 7 }
        val nonce = ByteArray(12) { 3 }
        val hex = pass.toByteArray().joinToString("") { "%02x".format(it) }
        val kek =
            SecretKeyFactory.getInstance("PBKDF2WithHmacSHA256")
                .generateSecret(PBEKeySpec(hex.toCharArray(), salt, 1_000, 256))
                .encoded
        val b64 = Base64.getEncoder()
        val header = "sotto:storekey-backup:v1:${b64.encodeToString(salt)}:1000"
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, SecretKeySpec(kek, "AES"), GCMParameterSpec(128, nonce))
        cipher.updateAAD(header.toByteArray(Charsets.US_ASCII))
        val envelope = "$header:${b64.encodeToString(nonce + cipher.doFinal(key))}"

        val result = codec.open(envelope, pass)

        assertTrue(result.toString(), result is OpenedEnvelope.Opened)
        assertArrayEquals(key, (result as OpenedEnvelope.Opened).key)
    }
}
