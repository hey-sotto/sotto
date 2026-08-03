// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.enroll

import com.doyledit.sotto.storekey.IdentityKeyWrapper
import com.doyledit.sotto.storekey.KeyWrapper
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File

/**
 * The sealed voiceprint store (issue #390), driven over a temp file with a plain wrapper (the
 * device wraps with a Keystore KEK; the seam keeps this off-device). The invariants that matter:
 * a saved voiceprint round-trips exactly, an unenrolled phone reads null, a blob that cannot be
 * opened reads as not-enrolled rather than throwing, and clear removes it.
 */
class VoiceprintVaultTest {
    private val folder = TemporaryFolder().also { it.create() }

    private fun vault(
        wrapper: KeyWrapper = IdentityKeyWrapper,
        file: File = folder.newFile(),
    ): WrappedFileVoiceprintVault = WrappedFileVoiceprintVault(file, wrapper)

    @Test
    fun aSavedVoiceprintRoundTripsExactly() {
        val file = File(folder.root, "voiceprint.enc")
        val voiceprint = floatArrayOf(0.1f, -0.2f, 0.3f, 0.44f)

        vault(file = file).save(voiceprint)

        assertArrayEquals(voiceprint, vault(file = file).load(), 0f)
    }

    @Test
    fun anUnenrolledPhoneReadsNull() {
        assertNull(WrappedFileVoiceprintVault(File(folder.root, "absent.enc"), IdentityKeyWrapper).load())
    }

    @Test
    fun aBlobThatCannotBeOpenedReadsAsNotEnrolled() {
        val file = folder.newFile()
        // A wrapper that always fails to unwrap stands in for a rotated Keystore KEK.
        val failing =
            object : KeyWrapper {
                override fun wrap(plaintext: ByteArray): ByteArray = plaintext

                override fun unwrap(blob: ByteArray): ByteArray = error("cannot open")
            }
        WrappedFileVoiceprintVault(file, IdentityKeyWrapper).save(floatArrayOf(1f, 2f))

        assertNull(WrappedFileVoiceprintVault(file, failing).load())
    }

    @Test
    fun clearRemovesTheVoiceprint() {
        val file = folder.newFile()
        val vault = WrappedFileVoiceprintVault(file, IdentityKeyWrapper)
        vault.save(floatArrayOf(1f, 2f))

        vault.clear()

        assertNull(vault.load())
    }

    @Test
    fun anEmptyVoiceprintIsRefused() {
        var threw = false
        try {
            vault().save(FloatArray(0))
        } catch (expected: IllegalArgumentException) {
            threw = true
        }
        assertTrue("an empty voiceprint must not be persisted", threw)
    }
}
