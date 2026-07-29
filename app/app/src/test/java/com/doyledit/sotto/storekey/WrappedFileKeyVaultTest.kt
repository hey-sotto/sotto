// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.storekey

import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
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
}
