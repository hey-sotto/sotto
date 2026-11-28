// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.storekey

import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import javax.crypto.KeyGenerator

class PendingKeyVaultTest {
    @get:Rule val tmp = TemporaryFolder()

    private val wrapper = AesGcmKeyWrapper(KeyGenerator.getInstance("AES").apply { init(256) }.generateKey())

    private fun file() = File(tmp.root, "store-key.enc")

    private fun vault(rename: (File, File) -> Boolean = { from, to -> from.renameTo(to) }) =
        WrappedFileKeyVault(file(), wrapper, rename = rename)

    @Test
    fun beginRotationStoresANew32ByteKeyAndLeavesTheActiveKeyAlone() =
        runBlocking {
            val vault = vault()
            val active = vault.loadOrCreateStoreKey()

            val pending = vault.beginRotation()

            assertEquals(32, pending.size)
            assertFalse("a fresh key, not the active one", pending.contentEquals(active))
            assertArrayEquals(pending, vault.peekPendingKey())
            assertArrayEquals("the active key is untouched", active, vault.loadOrCreateStoreKey())
        }

    @Test
    fun theActiveKeyIsUntouchedUntilPromote() =
        runBlocking {
            val vault = vault()
            val active = vault.loadOrCreateStoreKey()
            vault.beginRotation()

            assertArrayEquals(active, vault.peekStoreKey())
            assertArrayEquals(active, WrappedFileKeyVault(file(), wrapper).peekStoreKey())
        }

    @Test
    fun promoteMakesThePendingKeyActiveAndClearsTheSlot() =
        runBlocking {
            val vault = vault()
            vault.loadOrCreateStoreKey()
            val pending = vault.beginRotation()

            vault.promotePending()

            assertArrayEquals(pending, vault.peekStoreKey())
            assertNull(vault.peekPendingKey())
            assertArrayEquals(pending, WrappedFileKeyVault(file(), wrapper).peekStoreKey())
        }

    @Test
    fun discardDropsThePendingKeyAndKeepsTheActiveOne() =
        runBlocking {
            val vault = vault()
            val active = vault.loadOrCreateStoreKey()
            vault.beginRotation()

            vault.discardPending()

            assertNull(vault.peekPendingKey())
            assertArrayEquals(active, vault.peekStoreKey())
        }

    @Test
    fun aFailedPromoteLeavesTheOldActiveKeyWithItsPendingKey() =
        runBlocking {
            val vault = vault(rename = { _, _ -> false })
            val active = vault.loadOrCreateStoreKey()
            val pending = vault.beginRotation()

            assertThrows(IllegalStateException::class.java) { runBlocking { vault.promotePending() } }

            assertArrayEquals(active, vault.peekStoreKey())
            assertArrayEquals(pending, vault.peekPendingKey())
        }

    @Test
    fun aPromoteThatThrowsMidwayNeverLeavesNeitherKey() =
        runBlocking {
            val vault = vault(rename = { _, _ -> throw java.io.IOException("power cut") })
            val active = vault.loadOrCreateStoreKey()
            val pending = vault.beginRotation()

            assertThrows(java.io.IOException::class.java) { runBlocking { vault.promotePending() } }

            val reopened = WrappedFileKeyVault(file(), wrapper)
            assertArrayEquals(active, reopened.peekStoreKey())
            assertArrayEquals(pending, reopened.peekPendingKey())
        }

    @Test
    fun theSlotIsSealedOnDiskNotPlain() =
        runBlocking {
            val vault = vault()
            vault.loadOrCreateStoreKey()
            val pending = vault.beginRotation()

            val onDisk = File(tmp.root, "store-key.enc.pending").readBytes()

            assertFalse("the pending key is wrapped", onDisk.contentEquals(pending))
            assertNotNull(vault.peekPendingKey())
        }

    @Test
    fun aSecondBeginWhileOneIsPendingIsRefusedRatherThanOverwritten() =
        runBlocking {
            val vault = vault()
            vault.loadOrCreateStoreKey()
            val pending = vault.beginRotation()

            assertThrows(IllegalStateException::class.java) { runBlocking { vault.beginRotation() } }

            assertArrayEquals(pending, vault.peekPendingKey())
        }

    @Test
    fun beginWithNoActiveKeyIsRefusedSoRotationNeverMintsTheFirstKey() =
        runBlocking {
            assertThrows(IllegalStateException::class.java) { runBlocking { vault().beginRotation() } }
            assertFalse(file().exists())
        }

    @Test
    fun promoteWithNothingPendingIsRefused() =
        runBlocking {
            val vault = vault()
            val active = vault.loadOrCreateStoreKey()

            assertThrows(IllegalStateException::class.java) { runBlocking { vault.promotePending() } }

            assertArrayEquals(active, vault.peekStoreKey())
            assertTrue(vault.peekPendingKey() == null)
        }
}
