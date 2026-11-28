// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.storekey

import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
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
    fun peekReadsTheKeyButNeverCreatesOne() =
        runBlocking {
            val file = tmp.newFile("store-key.enc").also { it.delete() }
            val vault = WrappedFileKeyVault(file, wrapper())

            assertNull(vault.peekStoreKey())
            assertFalse("a read wrote nothing", file.exists())

            val key = vault.loadOrCreateStoreKey()
            assertArrayEquals(key, vault.peekStoreKey())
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

    // A pending rotation key is sealed under the KEK too. With a bare legacy active blob, "nothing
    // sealed" used to be true, so one Keystore hiccup reset the KEK and orphaned the pending key,
    // which the Mac may already hold.
    @Test
    fun aWrappedPendingKeyKeepsTheKekEvenWhenTheActiveBlobIsBare() {
        val resets = mutableListOf<Boolean>()

        val chosen =
            selectStoreKeyWrapper(blobLength = 32L, pendingLength = WRAPPED_BLOB_LEN) { reset ->
                resets += reset
                error("keystore unavailable")
            }

        assertEquals("the KEK is never reset", listOf(false), resets)
        assertThrows(IllegalStateException::class.java) { chosen.unwrap(ByteArray(WRAPPED_BLOB_LEN.toInt())) }
        assertThrows(IllegalStateException::class.java) { chosen.wrap(ByteArray(32)) }
    }

    @Test
    fun aBarePendingKeyStillAllowsTheFallbackLikeABareActiveOne() {
        val chosen = selectStoreKeyWrapper(blobLength = 32L, pendingLength = 32L) { error("keystore unavailable") }

        assertSame(IdentityKeyWrapper, chosen)
    }

    @Test
    fun aKeyStoredUnwrappedByTheOldFallbackStaysReadable() {
        // A phone whose Keystore was never usable kept its key as the bare 32 bytes. That blob
        // is already plaintext, so reading it the same way downgrades nothing.
        val chosen = selectStoreKeyWrapper(blobLength = 32L) { error("keystore unavailable") }

        assertSame(IdentityKeyWrapper, chosen)
    }

    @Test
    fun aBareKeyLeftByOneBadLaunchStaysReadableOnceTheKeystoreWorks() =
        runBlocking {
            // One launch whose Keystore failed minted the key unwrapped and may already have
            // handed it to the Mac. The next launch, with a working Keystore, must still read it
            // (a wrapped read of 32 bare bytes fails authentication and strands the key), and
            // the next write is wrapped.
            val file = tmp.newFile("store-key.enc")
            val bare = ByteArray(32) { 9 }
            file.writeBytes(bare)
            val keystore = wrapper()
            val chosen = selectStoreKeyWrapper(blobLength = file.length()) { keystore }
            val vault = WrappedFileKeyVault(file, chosen)

            assertArrayEquals(bare, vault.loadOrCreateStoreKey())

            vault.install(ByteArray(32) { 4 })
            assertEquals(WRAPPED_BLOB_LEN, file.length())
            assertArrayEquals(ByteArray(32) { 4 }, keystore.unwrap(file.readBytes()))
        }

    @Test
    fun aStaleKekIsReplacedOverABareKeySinceNothingWasSealedUnderIt() {
        val resets = mutableListOf<Boolean>()
        val fresh = wrapper()

        val chosen =
            selectStoreKeyWrapper(blobLength = 32L) { reset ->
                resets += reset
                if (reset) fresh else error("caller nonce prohibited")
            }

        assertEquals(listOf(false, true), resets)
        val bare = ByteArray(32) { 2 }
        assertArrayEquals("the bare key still reads as itself", bare, chosen.unwrap(bare))
        assertArrayEquals("and new writes are sealed by the fresh KEK", bare, fresh.unwrap(chosen.wrap(bare)))
    }

    @Test
    fun theDeferredVaultBuildsTheRealOneOnFirstUseAndOnlyOnce() =
        runBlocking {
            var builds = 0
            val file = tmp.newFile("store-key.enc").also { it.delete() }
            val vault =
                DeferredKeyVault {
                    builds++
                    WrappedFileKeyVault(file, wrapper())
                }
            assertEquals("asking for the vault does no Keystore work", 0, builds)

            val first = vault.loadOrCreateStoreKey()
            vault.install(ByteArray(32) { 6 })

            assertEquals(1, builds)
            assertEquals(32, first.size)
            assertArrayEquals(ByteArray(32) { 6 }, vault.loadOrCreateStoreKey())
        }

    @Test
    fun theDeferredVaultKeepsItsVaultWhileTheRebuildPredicateIsFalse() =
        runBlocking {
            // A working vault owns the mutex every write to the blob goes through, so building a
            // second one beside it would let two writers race on the same file.
            var builds = 0
            var checks = 0
            val file = tmp.newFile("store-key.enc").also { it.delete() }
            val vault =
                DeferredKeyVault(
                    rebuildWhen = {
                        checks++
                        false
                    },
                ) {
                    builds++
                    WrappedFileKeyVault(file, wrapper())
                }

            vault.loadOrCreateStoreKey()
            vault.install(ByteArray(32) { 3 })
            vault.loadOrCreateStoreKey()

            assertEquals(1, builds)
            assertTrue("the predicate is consulted before each later operation", checks >= 2)
        }

    @Test
    fun theDeferredVaultRetriesARefusingVaultUntilABuildWorks() =
        runBlocking {
            // The Keystore-refused case, wired the way AndroidStoreKeyVault wires it: a refusing
            // vault holds nothing and never writes, so each operation builds again rather than
            // repeating one refusal until the process dies. The first build that works is kept.
            var builds = 0
            var refused = true
            val file = tmp.newFile("store-key.enc")
            file.writeBytes(ByteArray(60))
            val vault =
                DeferredKeyVault(rebuildWhen = { refused }) {
                    builds++
                    if (builds <= 2) RefusingVault else WrappedFileKeyVault(file, wrapper()).also { refused = false }
                }
            assertThrows(IllegalStateException::class.java) { runBlocking { vault.loadOrCreateStoreKey() } }
            assertThrows(IllegalStateException::class.java) { runBlocking { vault.install(ByteArray(32)) } }
            assertEquals("each refused operation built again", 2, builds)

            vault.install(ByteArray(32) { 8 })

            assertEquals(3, builds)
            assertArrayEquals(ByteArray(32) { 8 }, vault.loadOrCreateStoreKey())
            assertEquals("the working vault is kept", 3, builds)
        }

    @Test
    fun anAtomicWriteReplacesTheBlobAndLeavesNoStagedFile() {
        val dir = tmp.newFolder("blobs")
        val file = File(dir, "store-key.enc")

        writeAtomically(file, "store-key", byteArrayOf(1, 2, 3))
        writeAtomically(file, "store-key", byteArrayOf(4))

        assertArrayEquals(byteArrayOf(4), file.readBytes())
        assertEquals(listOf("store-key.enc"), dir.list()!!.toList())
    }

    @Test
    fun theSweepTakesOnlyTheStagedFilesUnderItsOwnPrefix() {
        val dir = tmp.newFolder("sweep")
        listOf("store-key123.tmp", "store-key.enc", "voiceprint9.tmp", "other.tmp")
            .forEach { File(dir, it).writeText("x") }

        sweepTempFiles(dir, "store-key")

        assertEquals(setOf("store-key.enc", "voiceprint9.tmp", "other.tmp"), dir.list()!!.toSet())
    }

    private object RefusingVault : KeyVault {
        override suspend fun loadOrCreateStoreKey(): ByteArray = error("refused")

        override suspend fun install(key: ByteArray) {
            error("refused")
        }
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
