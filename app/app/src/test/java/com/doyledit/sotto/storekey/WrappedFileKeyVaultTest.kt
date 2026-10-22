// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.storekey

import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertSame
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import javax.crypto.KeyGenerator

class WrappedFileKeyVaultTest {
    @get:Rule val tmp = TemporaryFolder()

    private fun wrapper() = AesGcmKeyWrapper(KeyGenerator.getInstance("AES").apply { init(256) }.generateKey())

    @Test
    fun firstLoadGeneratesA32ByteKeyAndPersistsIt() =
        runBlocking {
            val file = tmp.newFile("store-key.enc").also { it.delete() }
            val vault = WrappedFileKeyVault(file, wrapper())

            val key = vault.loadOrCreateStoreKey()

            assertEquals(32, key.size)
            assertTrue("blob is persisted", file.exists() && file.length() > 0)
        }

    @Test
    fun secondLoadReturnsTheSameKey() =
        runBlocking {
            val file = tmp.newFile("store-key.enc").also { it.delete() }
            val vault = WrappedFileKeyVault(file, wrapper())

            val first = vault.loadOrCreateStoreKey()
            val second = vault.loadOrCreateStoreKey()

            assertArrayEquals(first, second)
        }

    @Test
    fun aNewVaultOverTheSameFileAndWrapperReadsBackTheKey() =
        runBlocking {
            val file = tmp.newFile("store-key.enc").also { it.delete() }
            val sharedWrapper = wrapper()

            val original = WrappedFileKeyVault(file, sharedWrapper).loadOrCreateStoreKey()
            val reopened = WrappedFileKeyVault(file, sharedWrapper).loadOrCreateStoreKey()

            assertArrayEquals("survives a process restart", original, reopened)
        }

    @Test
    fun theKeyIsNeverStoredInPlaintextWhenWrapped() =
        runBlocking {
            val file = tmp.newFile("store-key.enc").also { it.delete() }
            val vault = WrappedFileKeyVault(file, wrapper())

            val key = vault.loadOrCreateStoreKey()

            val onDisk = file.readBytes()
            assertTrue("wrapped blob differs from the raw key", !onDisk.contentEquals(key))
        }

    @Test
    fun aWrapThatFailsLeavesNoKeyFileAndNoTempFileBehind() =
        runBlocking {
            // The Keystore can refuse the wrap outright (it did on a real phone, #371). A half
            // done write must not leave a zero-byte temp file to accumulate on every retry.
            val dir = tmp.newFolder("vault")
            val file = File(dir, "store-key.enc")
            val refusing =
                object : KeyWrapper {
                    override fun wrap(plaintext: ByteArray): ByteArray = error("refused")

                    override fun unwrap(blob: ByteArray): ByteArray = blob
                }

            assertThrows(IllegalStateException::class.java) {
                runBlocking { WrappedFileKeyVault(file, refusing).loadOrCreateStoreKey() }
            }

            assertEquals(emptyList<String>(), dir.list()!!.toList())
        }

    @Test
    fun aWorkingKeystoreWrapperIsUsedAsIs() {
        val resets = mutableListOf<Boolean>()
        val working = wrapper()

        val chosen = selectStoreKeyWrapper(blobLength = null) { reset -> working.also { resets += reset } }

        assertSame(working, chosen)
        assertEquals(listOf(false), resets)
    }

    @Test
    fun aStaleKekIsReplacedWhenNoKeyWasEverSealedUnderIt() {
        // A KEK minted before the caller-nonce fix refuses every wrap, so nothing was ever
        // sealed under it and replacing it loses nothing.
        val resets = mutableListOf<Boolean>()
        val fresh = wrapper()

        val chosen =
            selectStoreKeyWrapper(blobLength = null) { reset ->
                resets += reset
                if (reset) fresh else error("caller nonce prohibited")
            }

        assertSame(fresh, chosen)
        assertEquals(listOf(false, true), resets)
    }

    @Test
    fun aWrappedKeyFileIsNeitherReadNorOverwrittenWhenTheKeystoreFails() {
        // With a wrapped blob on disk the KEK is what sealed it: deleting it would orphan the
        // Mac's ciphertext, and falling back to plaintext would let a restore write the key
        // over the wrapped blob unencrypted. So the vault refuses both directions instead.
        val resets = mutableListOf<Boolean>()

        val chosen =
            selectStoreKeyWrapper(blobLength = WRAPPED_BLOB_LEN) { reset ->
                resets += reset
                error("keystore unavailable")
            }

        assertEquals(listOf(false), resets)
        assertThrows(IllegalStateException::class.java) { chosen.wrap(ByteArray(32)) }
        assertThrows(IllegalStateException::class.java) { chosen.unwrap(ByteArray(WRAPPED_BLOB_LEN.toInt())) }
    }

    @Test
    fun aKeyStoredUnwrappedByTheOldFallbackStaysReadable() {
        // A phone whose Keystore was never usable kept its key as the bare 32 bytes. That blob
        // is already plaintext, so reading it the same way downgrades nothing.
        val chosen = selectStoreKeyWrapper(blobLength = 32L) { error("keystore unavailable") }

        assertSame(IdentityKeyWrapper, chosen)
    }

    @Test
    fun anUnusableKeystoreFallsBackToTheUnwrappedBlob() {
        val chosen = selectStoreKeyWrapper(blobLength = null) { error("no keystore") }

        assertSame(IdentityKeyWrapper, chosen)
    }

    @Test
    fun anUnreadableExistingFileFailsLoudRatherThanRegenerating() =
        runBlocking {
            val file = tmp.newFile("store-key.enc")
            file.writeBytes(byteArrayOf(1, 2, 3, 4, 5)) // not a valid wrapped blob
            val vault = WrappedFileKeyVault(file, wrapper())

            assertThrows(IllegalStateException::class.java) {
                runBlocking { vault.loadOrCreateStoreKey() }
            }
            // and it did not overwrite the file with a new key
            assertArrayEquals(byteArrayOf(1, 2, 3, 4, 5), file.readBytes())
        }

    @Test
    fun aKeyThatDoesNotDecryptTo32BytesFailsLoud() =
        runBlocking {
            val file = tmp.newFile("store-key.enc")
            val shared = wrapper()
            file.writeBytes(shared.wrap(ByteArray(8))) // decrypts fine, but wrong length
            val vault = WrappedFileKeyVault(file, shared)
            assertThrows(IllegalStateException::class.java) {
                runBlocking { vault.loadOrCreateStoreKey() }
            }
            Unit
        }

    private companion object {
        // nonce (12) + key (32) + GCM tag (16)
        const val WRAPPED_BLOB_LEN = 60L
    }
}
