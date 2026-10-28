// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.enroll

import com.doyledit.sotto.storekey.IdentityKeyWrapper
import com.doyledit.sotto.storekey.KeyWrapper
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File

/**
 * The sealed voiceprint store (issue #390), now holding a *set* of embeddings (the owner's clean
 * utterances plus augmented variants), driven over a temp file with a plain wrapper. The invariants:
 * a saved set round-trips exactly, an unenrolled phone reads null, a blob that cannot be opened (or
 * an older single-vector blob) reads as not-enrolled, clear removes it, and a refused write leaves
 * nothing behind.
 */
class VoiceprintVaultTest {
    private val folder = TemporaryFolder().also { it.create() }

    private val sampleSet =
        arrayOf(floatArrayOf(0.1f, -0.2f, 0.3f, 0.44f), floatArrayOf(-0.5f, 0.6f, 0.1f, 0.2f))

    @Test
    fun aSavedSetRoundTripsExactly() {
        val file = File(folder.root, "voiceprint.enc")
        WrappedFileVoiceprintVault(file, IdentityKeyWrapper).save(sampleSet)

        val loaded = WrappedFileVoiceprintVault(file, IdentityKeyWrapper).load()!!
        assertEquals(sampleSet.size, loaded.size)
        assertArrayEquals(sampleSet[0], loaded[0], 0f)
        assertArrayEquals(sampleSet[1], loaded[1], 0f)
    }

    @Test
    fun anUnenrolledPhoneReadsNull() {
        assertNull(WrappedFileVoiceprintVault(File(folder.root, "absent.enc"), IdentityKeyWrapper).load())
    }

    @Test
    fun aBlobThatCannotBeOpenedReadsAsNotEnrolled() {
        val file = folder.newFile()
        val failing =
            object : KeyWrapper {
                override fun wrap(plaintext: ByteArray): ByteArray = plaintext

                override fun unwrap(blob: ByteArray): ByteArray = error("cannot open")
            }
        WrappedFileVoiceprintVault(file, IdentityKeyWrapper).save(sampleSet)

        assertNull(WrappedFileVoiceprintVault(file, failing).load())
    }

    @Test
    fun aBlobWithoutTheMagicReadsAsNotEnrolled() {
        // An older single-voiceprint file (raw floats, no VPS1 header) must read as not-enrolled.
        val file = folder.newFile()
        file.writeBytes(byteArrayOf(1, 2, 3, 4, 5, 6, 7, 8))

        assertNull(WrappedFileVoiceprintVault(file, IdentityKeyWrapper).load())
    }

    @Test
    fun clearRemovesTheVoiceprint() {
        val file = folder.newFile()
        val vault = WrappedFileVoiceprintVault(file, IdentityKeyWrapper)
        vault.save(sampleSet)

        vault.clear()

        assertNull(vault.load())
    }

    @Test
    fun aRefusedWrapLeavesNoTempFile() {
        // The Keystore can refuse a wrap outright (a KEK that forbids a caller nonce did, on every
        // save), and each attempt must not strand a zero-byte temp file in the app's files dir.
        val dir = folder.newFolder("vault")
        val refusing =
            object : KeyWrapper {
                override fun wrap(plaintext: ByteArray): ByteArray = error("refused")

                override fun unwrap(blob: ByteArray): ByteArray = blob
            }

        assertThrows(IllegalStateException::class.java) {
            WrappedFileVoiceprintVault(File(dir, "voiceprint.enc"), refusing).save(sampleSet)
        }

        assertEquals(emptyList<String>(), dir.list()!!.toList())
    }

    @Test
    fun anEmptySetIsRefused() {
        var threw = false
        try {
            WrappedFileVoiceprintVault(folder.newFile(), IdentityKeyWrapper).save(emptyArray())
        } catch (expected: IllegalArgumentException) {
            threw = true
        }
        assertTrue("an empty set must not be persisted", threw)
    }
}
