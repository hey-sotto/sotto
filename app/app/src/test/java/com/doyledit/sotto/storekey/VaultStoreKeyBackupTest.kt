// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.storekey

import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import javax.crypto.KeyGenerator

/**
 * Export and restore over a real vault (issue #371): the path that lets a store key survive a
 * reinstall or a new phone, which is the only thing standing between the Mac's ciphertext and
 * permanent orphaning.
 */
class VaultStoreKeyBackupTest {
    @get:Rule val tmp = TemporaryFolder()

    private val codec = Pbkdf2GcmEnvelope(iterations = 1_000)
    private val passphrase = "correct horse battery staple"

    private fun wrapper() = AesGcmKeyWrapper(KeyGenerator.getInstance("AES").apply { init(256) }.generateKey())

    private fun vault() = WrappedFileKeyVault(tmp.newFile().also { it.delete() }, wrapper())

    private fun backup(vault: KeyVault) = VaultStoreKeyBackup(vault, codec)

    @Test
    fun aBackupTakenOnOnePhoneRestoresTheSameKeyOnAnother() =
        runTest {
            val old = vault()
            val original = old.loadOrCreateStoreKey()
            val exported = backup(old).export(passphrase, passphrase)

            val envelope = (exported as ExportResult.Ready).envelope
            val fresh = vault()
            assertEquals(RestoreResult.Restored, backup(fresh).restore(envelope, passphrase))

            assertArrayEquals("the new phone now holds the old key", original, fresh.loadOrCreateStoreKey())
        }

    @Test
    fun exportingBeforeTheKeyExistsMintsAndBacksUpTheKeyItWillDeliver() =
        runTest {
            val vault = vault()

            val exported = backup(vault).export(passphrase, passphrase)

            val envelope = (exported as ExportResult.Ready).envelope
            val opened = codec.open(envelope, passphrase) as OpenedEnvelope.Opened
            assertArrayEquals(vault.loadOrCreateStoreKey(), opened.key)
        }

    @Test
    fun aPassphraseTooShortToProtectTheFileIsRefused() =
        runTest {
            val vault = RecordingVault()

            val result = backup(vault).export("short", "short")

            assertEquals(ExportResult.Failed(ExportFailure.PASSPHRASE_TOO_SHORT), result)
            assertEquals("the key is not even read", 0, vault.reads)
        }

    @Test
    fun aMistypedConfirmationIsRefusedSoNoUnopenableFileIsWritten() =
        runTest {
            val result = backup(RecordingVault()).export(passphrase, passphrase + "x")

            assertEquals(ExportResult.Failed(ExportFailure.PASSPHRASE_MISMATCH), result)
        }

    @Test
    fun aVaultThatCannotProduceTheKeyIsReportedRatherThanThrown() =
        runTest {
            val result = backup(RecordingVault(failRead = true)).export(passphrase, passphrase)

            assertEquals(ExportResult.Failed(ExportFailure.KEY_UNAVAILABLE), result)
        }

    @Test
    fun aWrongPassphraseOnRestoreInstallsNothing() =
        runTest {
            val envelope = codec.seal(ByteArray(32) { 4 }, passphrase)
            val vault = RecordingVault()

            val result = backup(vault).restore(envelope, "wrong passphrase entirely")

            assertEquals(RestoreResult.Failed(RestoreFailure.WRONG_PASSPHRASE), result)
            assertNull("nothing reached the vault", vault.installed)
        }

    @Test
    fun aFileThatIsNotABackupIsReportedAsSuch() =
        runTest {
            val vault = RecordingVault()

            val result = backup(vault).restore("this is my grocery list", passphrase)

            assertEquals(RestoreResult.Failed(RestoreFailure.NOT_A_BACKUP), result)
            assertNull(vault.installed)
        }

    @Test
    fun aPayloadThatIsNotAThirtyTwoByteKeyIsRefusedBeforeItIsInstalled() =
        runTest {
            val vault = RecordingVault()

            val result = backup(vault).restore(codec.seal(ByteArray(8), passphrase), passphrase)

            assertEquals(RestoreResult.Failed(RestoreFailure.NOT_A_STORE_KEY), result)
            assertNull(vault.installed)
        }

    @Test
    fun aVaultThatRefusesTheInstallIsReportedRatherThanThrown() =
        runTest {
            val vault = RecordingVault(failInstall = true)

            val result = backup(vault).restore(codec.seal(ByteArray(32) { 5 }, passphrase), passphrase)

            assertEquals(RestoreResult.Failed(RestoreFailure.NOT_INSTALLED), result)
        }

    @Test
    fun anInstallAlreadyUnderwayWhenTheAttemptIsCancelledFinishesAndIsReported() =
        runTest {
            // The vault write is atomic and cannot be taken back, so a cancel that lands during it
            // must not also swallow the news that the phone's key changed.
            val vault = GatedVault()
            val envelope = codec.seal(ByteArray(32) { 7 }, passphrase)
            val backup = VaultStoreKeyBackup(vault, codec, StandardTestDispatcher(testScheduler))
            var result: RestoreResult? = null
            val job = launch { result = backup.restore(envelope, passphrase) }

            vault.entered.await()
            job.cancel()
            vault.gate.complete(Unit)
            job.join()

            assertArrayEquals(ByteArray(32) { 7 }, vault.installed)
            assertEquals(RestoreResult.Restored, result)
        }

    private class GatedVault : KeyVault {
        val entered = CompletableDeferred<Unit>()
        val gate = CompletableDeferred<Unit>()
        var installed: ByteArray? = null

        override suspend fun loadOrCreateStoreKey(): ByteArray = error("restore never reads the key")

        override suspend fun install(key: ByteArray) {
            entered.complete(Unit)
            gate.await()
            installed = key.copyOf()
        }
    }

    private class RecordingVault(
        private val failRead: Boolean = false,
        private val failInstall: Boolean = false,
    ) : KeyVault {
        var reads = 0
        var installed: ByteArray? = null

        override suspend fun loadOrCreateStoreKey(): ByteArray {
            reads++
            if (failRead) error("the store key file is unreadable")
            return ByteArray(32) { 1 }
        }

        override suspend fun install(key: ByteArray) {
            if (failInstall) error("the key could not be persisted")
            // A copy, per the KeyVault contract: the caller wipes its array once this returns.
            installed = key.copyOf()
        }
    }
}
