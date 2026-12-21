// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.settings

import androidx.lifecycle.viewModelScope
import com.doyledit.sotto.R
import com.doyledit.sotto.settings.AppPreferencesStore
import com.doyledit.sotto.settings.FakePreferenceBackend
import com.doyledit.sotto.settings.LocalDataEraser
import com.doyledit.sotto.storekey.ConfirmResult
import com.doyledit.sotto.storekey.ExportResult
import com.doyledit.sotto.storekey.FakeRotationState
import com.doyledit.sotto.storekey.KeyRotationController
import com.doyledit.sotto.storekey.ProbeResult
import com.doyledit.sotto.storekey.Readiness
import com.doyledit.sotto.storekey.RestoreResult
import com.doyledit.sotto.storekey.RotateResult
import com.doyledit.sotto.storekey.RotatingFakeVault
import com.doyledit.sotto.storekey.RotationOutcome
import com.doyledit.sotto.storekey.RotationStatus
import com.doyledit.sotto.storekey.ScriptedUnlockClient
import com.doyledit.sotto.storekey.StoreKeyBackup
import com.doyledit.sotto.storekey.StoreKeyDeliverer
import com.doyledit.sotto.storekey.StoreRotationClient
import com.doyledit.sotto.storekey.storeKeyDigest
import com.doyledit.sotto.transport.MacPeerStore
import com.doyledit.sotto.voice.VoicePreferencesStore
import com.doyledit.sotto.voice.macstt.PreferenceMacTranscriptionPolicy
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.test.setMain
import org.junit.After
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File

/** The Settings side of store-key rotation (issue #468): dialog, progress, result, backup prompt. */
@OptIn(ExperimentalCoroutinesApi::class)
class SettingsRotationViewModelTest {
    @get:Rule
    val tmp = TemporaryFolder()

    private val dispatcher = StandardTestDispatcher()

    @Before
    fun setUp() = Dispatchers.setMain(dispatcher)

    @After
    fun tearDown() = Dispatchers.resetMain()

    private class Client : StoreRotationClient {
        var answer: RotateResult = RotateResult.Rotated
        var gate: CompletableDeferred<Unit>? = null
        var rotates = 0

        override suspend fun rotate(
            oldKeyB64: String,
            newKeyB64: String,
        ): RotateResult {
            rotates++
            gate?.await()
            return answer
        }

        override suspend fun confirm(keyB64: String) = ConfirmResult.Confirmed

        override suspend fun probe(keyB64: String) = ProbeResult.Verified
    }

    private val client = Client()
    private val state = FakeRotationState()
    private val vault = RotatingFakeVault()
    private var readiness = Readiness.Ready
    private var readinessGate: CompletableDeferred<Unit>? = null
    private var controller: KeyRotationController? = null
    private val appBackend = FakePreferenceBackend()
    private val chatBackend = FakePreferenceBackend()
    private val voiceBackend = FakePreferenceBackend()
    private lateinit var peerFile: File
    private var pairedNode: String? = "a".repeat(64)

    private val backup =
        object : StoreKeyBackup {
            override suspend fun export(
                passphrase: String,
                confirmation: String,
            ) = ExportResult.Ready("envelope", storeKeyDigest(vault.active!!))

            override suspend fun restore(
                envelope: String,
                passphrase: String,
            ) = RestoreResult.Restored
        }

    private fun viewModel(): SettingsViewModel {
        val filesDir = tmp.newFolder()
        peerFile = File(filesDir, "mac-peer.json")
        pairedNode?.let { peerFile.writeText("""{"nodeId":"$it","relayUrl":"https://mac-relay.example.org"}""") }
        val unlock = ScriptedUnlockClient(Readiness.Ready)
        val deliverer = StoreKeyDeliverer(vault, unlock)
        val controller =
            controller ?: KeyRotationController(
                vault = vault,
                client = client,
                readiness = {
                    readinessGate?.await()
                    readiness
                },
                deliverer = deliverer,
                state = state,
                paired = { MacPeerStore(peerFile).load() != null },
                scope = CoroutineScope(SupervisorJob() + dispatcher),
            ).also { this.controller = it }
        return SettingsViewModel(
            preferences = AppPreferencesStore(appBackend, chatBackend),
            voice = VoicePreferencesStore(voiceBackend),
            macTranscription = PreferenceMacTranscriptionPolicy(FakePreferenceBackend()),
            eraser =
                LocalDataEraser(
                    filesDir = filesDir,
                    preferences = listOf(appBackend, chatBackend, voiceBackend),
                    revoker = {},
                ),
            pairedPeer = { MacPeerStore(peerFile).load() },
            about = AboutInfo(),
            storeKeyBackup = backup,
            keyDelivery = deliverer,
            rotation = controller,
        )
    }

    // Submits the open export prompt and reports the file written, as the screen does.
    private fun TestScope.saveBackup(subject: SettingsViewModel) {
        subject.onKeyBackup(KeyBackupIntent.PassphraseChanged(PASS))
        subject.onKeyBackup(KeyBackupIntent.ConfirmationChanged(PASS))
        subject.onKeyBackup(KeyBackupIntent.Submit)
        advanceUntilIdle()
        subject.onKeyBackup(KeyBackupIntent.SaveResult(saved = true))
        advanceUntilIdle()
    }

    @Test
    fun askingShowsTheConfirmationAndSendsNothing() =
        runTest(dispatcher) {
            val subject = viewModel()

            subject.askRotateKey()

            assertTrue(subject.state.value.confirmingRotation)
            assertEquals(0, client.rotates)
        }

    @Test
    fun cancellingTheConfirmationChangesNothing() =
        runTest(dispatcher) {
            val subject = viewModel()
            subject.askRotateKey()

            subject.dismissRotateKey()
            advanceUntilIdle()

            assertFalse(subject.state.value.confirmingRotation)
            assertEquals(0, client.rotates)
            assertNull(vault.pending)
        }

    @Test
    fun confirmingRotatesAndOpensTheBackupExportRightAfter() =
        runTest(dispatcher) {
            val subject = viewModel()
            subject.askRotateKey()

            subject.rotateKey()
            advanceUntilIdle()

            assertFalse(subject.state.value.confirmingRotation)
            assertEquals(RotationOutcome.Rotated, subject.state.value.rotation.outcome)
            assertEquals(KeyBackupMode.EXPORT, subject.state.value.keyBackup.prompt?.mode)
        }

    @Test
    fun theRotateActionStaysOffUntilTheNewKeyIsBackedUp() =
        runTest(dispatcher) {
            val subject = viewModel()
            subject.rotateKey()
            advanceUntilIdle()
            assertTrue(subject.state.value.rotation.backupOwed)
            assertFalse(subject.state.value.rotation.rotateAllowed)

            subject.rotateKey()
            advanceUntilIdle()
            assertEquals("no second request", 1, client.rotates)
            assertEquals(RotationOutcome.BackupOwed, subject.state.value.rotation.outcome)

            saveBackup(subject)
            assertFalse(state.backupOwed || state.confirmOwed)
            assertTrue(subject.state.value.rotation.rotateAllowed)
            subject.rotateKey()
            advanceUntilIdle()
            assertEquals(2, client.rotates)
        }

    @Test
    fun theRotateActionIsDisabledWhileOneRuns() =
        runTest(dispatcher) {
            client.gate = CompletableDeferred()
            val subject = viewModel()

            subject.rotateKey()
            advanceUntilIdle()
            assertTrue(subject.state.value.rotation.inFlight)
            subject.rotateKey()
            subject.askRotateKey()
            advanceUntilIdle()

            assertEquals(1, client.rotates)
            assertFalse("no dialog while one runs", subject.state.value.confirmingRotation)
            client.gate!!.complete(Unit)
            advanceUntilIdle()
            assertFalse(subject.state.value.rotation.inFlight)
        }

    @Test
    fun aFailureShowsItsOutcomeAndOpensNoBackupPrompt() =
        runTest(dispatcher) {
            client.answer = RotateResult.Failed("messages.content")
            val subject = viewModel()

            subject.rotateKey()
            advanceUntilIdle()

            assertEquals(RotationOutcome.RolledBack("messages.content"), subject.state.value.rotation.outcome)
            assertNull(subject.state.value.keyBackup.prompt)
        }

    @Test
    fun savingTheBackupClearsTheOwedBackup() =
        runTest(dispatcher) {
            val subject = viewModel()
            subject.rotateKey()
            advanceUntilIdle()
            assertTrue(subject.state.value.rotation.backupOwed)

            saveBackup(subject)

            assertFalse(subject.state.value.rotation.backupOwed)
            assertFalse(state.backupOwed)
        }

    @Test
    fun aFailedBackupWriteLeavesTheBackupOwed() =
        runTest(dispatcher) {
            val subject = viewModel()
            subject.rotateKey()
            advanceUntilIdle()

            subject.onKeyBackup(KeyBackupIntent.PassphraseChanged(PASS))
            subject.onKeyBackup(KeyBackupIntent.ConfirmationChanged(PASS))
            subject.onKeyBackup(KeyBackupIntent.Submit)
            advanceUntilIdle()
            subject.onKeyBackup(KeyBackupIntent.SaveResult(saved = false))
            advanceUntilIdle()

            assertTrue(subject.state.value.rotation.backupOwed)
        }

    @Test
    fun dismissingTheResultClearsIt() =
        runTest(dispatcher) {
            client.answer = RotateResult.Locked
            val subject = viewModel()
            subject.rotateKey()
            advanceUntilIdle()

            subject.dismissRotationResult()
            advanceUntilIdle()

            assertNull(subject.state.value.rotation.outcome)
        }

    @Test
    fun aRePairClearsTheResultShownForTheOldMac() =
        runTest(dispatcher) {
            client.answer = RotateResult.Locked
            val subject = viewModel()
            subject.rotateKey()
            advanceUntilIdle()
            assertEquals(RotationOutcome.MacLocked, subject.state.value.rotation.outcome)

            peerFile.writeText("""{"nodeId":"${"b".repeat(64)}"}""")
            subject.refresh()
            advanceUntilIdle()

            assertNull(subject.state.value.rotation.outcome)
        }

    @Test
    fun eraseEverythingClearsTheRotationStateAndItsFlags() =
        runTest(dispatcher) {
            val subject = viewModel()
            subject.rotateKey()
            advanceUntilIdle()
            assertTrue(state.backupOwed)

            subject.ask(DestructiveAction.ERASE)
            subject.confirm()
            advanceUntilIdle()

            assertEquals(com.doyledit.sotto.storekey.RotationStatus(), subject.state.value.rotation)
            assertFalse(state.backupOwed || state.confirmOwed)
        }

    @Test
    fun anOwedBackupFoundOnResumeOpensTheExportOnce() =
        runTest(dispatcher) {
            state.backupOwed = true
            val subject = viewModel()

            subject.refresh()
            advanceUntilIdle()
            assertEquals(KeyBackupMode.EXPORT, subject.state.value.keyBackup.prompt?.mode)

            subject.onKeyBackup(KeyBackupIntent.Dismiss)
            subject.refresh()
            advanceUntilIdle()
            assertNull("not nagged again this session", subject.state.value.keyBackup.prompt)
            assertTrue(subject.state.value.rotation.backupOwed)
        }

    // --- Fix round 1 ----------------------------------------------------------------------

    @Test
    fun leavingSettingsMidRotationDoesNotDropTheMacsAnswer() =
        runTest(dispatcher) {
            client.gate = CompletableDeferred()
            val subject = viewModel()
            subject.rotateKey()
            advanceUntilIdle()
            assertTrue(subject.state.value.rotation.inFlight)

            // The owner backs out: the ViewModel's scope is cancelled while the Mac still rewrites.
            subject.viewModelScope.cancel()
            client.gate!!.complete(Unit)
            advanceUntilIdle()

            assertArrayEquals("the new key was promoted anyway", ByteArray(32) { 101 }, vault.active)
            assertTrue("the backup is still owed", state.backupOwed)
        }

    @Test
    fun eraseAndRestoreAndUnpairAreRefusedWhileARotationRuns() =
        runTest(dispatcher) {
            client.gate = CompletableDeferred()
            val subject = viewModel()
            subject.rotateKey()
            advanceUntilIdle()

            subject.ask(DestructiveAction.ERASE)
            subject.ask(DestructiveAction.UNPAIR)
            val effects = mutableListOf<SettingsEffect>()
            val watcher = launch { subject.effects.collect { effects += it } }
            subject.onKeyBackup(KeyBackupIntent.StartRestore)
            advanceUntilIdle()
            watcher.cancel()

            assertTrue("no file picker opened", effects.isEmpty())
            assertNull(subject.state.value.confirming)
            assertNull(subject.state.value.keyBackup.prompt)
            client.gate!!.complete(Unit)
            advanceUntilIdle()
        }

    @Test
    fun theActiveKeyCannotBeBackedUpWhileARotationIsUnsettled() =
        runTest(dispatcher) {
            client.answer = RotateResult.Unknown
            val subject = viewModel()
            subject.rotateKey()
            advanceUntilIdle()
            assertTrue(subject.state.value.rotation.unresolved)

            subject.onKeyBackup(KeyBackupIntent.StartExport)
            advanceUntilIdle()

            assertNull("the active key may no longer open the Mac's store", subject.state.value.keyBackup.prompt)
        }

    @Test
    fun resumingSettingsSettlesAPendingKeyOnAMacThatStayedUnlocked() =
        runTest(dispatcher) {
            vault.pending = ByteArray(32) { 55 }
            val subject = viewModel()

            subject.refresh()
            advanceUntilIdle()

            assertArrayEquals(ByteArray(32) { 55 }, vault.active)
            assertEquals(RotationOutcome.Rotated, subject.state.value.rotation.outcome)
            assertEquals(KeyBackupMode.EXPORT, subject.state.value.keyBackup.prompt?.mode)
        }

    // --- Fix round 2 ----------------------------------------------------------------------

    @Test
    fun aPendingKeyBlocksTheExportFromTheFirstRefreshEvenWhileTheProbeNeverAnswers() =
        runTest(dispatcher) {
            val subject = viewModel()
            runCurrent()
            vault.pending = ByteArray(32) { 55 }
            readinessGate = CompletableDeferred()

            subject.refresh()
            runCurrent()

            assertTrue("the probe is still waiting", readinessGate?.isCompleted == false)
            assertTrue(subject.state.value.rotation.unresolved)
            subject.onKeyBackup(KeyBackupIntent.StartExport)
            runCurrent()
            assertNull(subject.state.value.keyBackup.prompt)
            readinessGate!!.complete(Unit)
            advanceUntilIdle()
        }

    @Test
    fun aFinishedBackupIsNotOfferedAgainWhenSettingsIsReopened() =
        runTest(dispatcher) {
            val first = viewModel()
            first.rotateKey()
            advanceUntilIdle()
            saveBackup(first)
            assertFalse(state.backupOwed)
            assertEquals(RotationOutcome.Rotated, first.state.value.rotation.outcome)

            val reopened = viewModel()
            advanceUntilIdle()

            assertNull("the backup is done: no prompt", reopened.state.value.keyBackup.prompt)
        }

    @Test
    fun eraseUnpairAndRestoreStayAvailableWhileARotationIsUnresolved() =
        runTest(dispatcher) {
            client.answer = RotateResult.Unknown
            val subject = viewModel()
            subject.rotateKey()
            advanceUntilIdle()
            assertTrue(subject.state.value.rotation.unresolved)
            assertFalse(subject.state.value.rotation.destructiveBlocked)

            subject.ask(DestructiveAction.UNPAIR)
            assertEquals(DestructiveAction.UNPAIR, subject.state.value.confirming)
            subject.dismiss()
            subject.ask(DestructiveAction.ERASE)
            assertEquals(DestructiveAction.ERASE, subject.state.value.confirming)
            subject.dismiss()
            val effects = mutableListOf<SettingsEffect>()
            val watcher = launch { subject.effects.collect { effects += it } }
            subject.onKeyBackup(KeyBackupIntent.StartRestore)
            advanceUntilIdle()
            watcher.cancel()
            assertTrue("the file picker opened", effects.any { it is SettingsEffect.KeyBackup })
        }

    @Test
    fun eraseWithAnUnresolvedRotationDropsThePendingKeyAndEveryFlag() =
        runTest(dispatcher) {
            client.answer = RotateResult.Unknown
            val subject = viewModel()
            subject.rotateKey()
            advanceUntilIdle()
            assertTrue(subject.state.value.rotation.unresolved)
            state.pendingPeer = "other-mac"
            state.backupOwed = true
            state.confirmOwed = true
            state.owedPeer = "other-mac"

            subject.ask(DestructiveAction.ERASE)
            subject.confirm()
            advanceUntilIdle()

            assertEquals(com.doyledit.sotto.storekey.RotationStatus(), subject.state.value.rotation)
            assertNull(state.pendingPeer)
            assertNull(state.owedPeer)
            assertFalse(state.backupOwed || state.confirmOwed)
        }

    @Test
    fun theHoldTextSaysBackUpOnlyWhenTheBackupIsOwed() {
        assertEquals(R.string.rotation_back_up_first, holdTextRes(RotationStatus(backupOwed = true)))
        assertEquals(
            R.string.rotation_back_up_first,
            holdTextRes(RotationStatus(backupOwed = true, confirmOwed = true)),
        )
        assertEquals(R.string.rotation_confirm_first, holdTextRes(RotationStatus(confirmOwed = true)))
        assertNull(holdTextRes(RotationStatus()))
    }

    @Test
    fun theOutcomeLineNamesTheBackupOrTheOldCopyAndNothingElse() {
        assertEquals(R.string.rotation_back_up_first, holdOutcomeTextRes(RotationOutcome.BackupOwed))
        assertEquals(R.string.rotation_confirm_first, holdOutcomeTextRes(RotationOutcome.ConfirmOwed))
        val others: List<RotationOutcome> =
            listOf(
                RotationOutcome.Rotated,
                RotationOutcome.RolledBack(null),
                RotationOutcome.EncryptionDisabled,
                RotationOutcome.OldKeyRefused,
                RotationOutcome.TryAgain,
                RotationOutcome.MacLocked,
                RotationOutcome.MacUnreachable,
                RotationOutcome.NotPaired,
                RotationOutcome.MismatchHeld,
                RotationOutcome.Unresolved,
                RotationOutcome.VaultFailed,
                RotationOutcome.PromoteFailed,
                RotationOutcome.OtherMacPending,
            )
        others.forEach { assertNull("$it has no hold text", holdOutcomeTextRes(it)) }
    }

    @Test
    fun theRotatedLineAsksForTheBackupOnlyWhileOneIsOwedAndTheKeyIsSettled() {
        val owed = RotationStatus(backupOwed = true, outcome = RotationOutcome.Rotated)
        assertEquals(BackupLine.BACK_UP_NOW, backupLine(owed))
        assertEquals(BackupLine.BACKED_UP, backupLine(owed.copy(backupOwed = false)))
        assertEquals(BackupLine.NONE, backupLine(owed.copy(unresolved = true)))
        assertEquals(BackupLine.BACK_UP_NOW, backupLine(owed.copy(outcome = null)))
        assertEquals(BackupLine.NONE, backupLine(RotationStatus()))
    }

    // --- Fix round 4 ----------------------------------------------------------------------

    @Test
    fun theAutoOfferedBackupIsNotOpenedWhileARotationRunsInAnotherVisit() =
        runTest(dispatcher) {
            // Held before the Mac is asked, so no pending key exists yet: only inFlight guards it.
            readinessGate = CompletableDeferred()
            val first = viewModel()
            first.rotateKey()
            runCurrent()
            assertTrue(first.state.value.rotation.inFlight)
            // A backup is owed from an earlier rotation (a new one is refused while it is, so this
            // is set once this one is already running).
            state.backupOwed = true

            val reopened = viewModel()
            reopened.refresh()
            advanceUntilIdle()

            assertNull("no export of the old key mid-rotation", reopened.state.value.keyBackup.prompt)
            readinessGate!!.complete(Unit)
            advanceUntilIdle()
        }

    @Test
    fun eraseEmptiesThePendingSlotOnDisk() =
        runTest(dispatcher) {
            client.answer = RotateResult.Unknown
            val subject = viewModel()
            subject.rotateKey()
            advanceUntilIdle()
            val pendingBlob = File(peerFile.parentFile, "store-key.enc.pending").also { it.writeText("sealed") }

            subject.ask(DestructiveAction.ERASE)
            subject.confirm()
            advanceUntilIdle()

            assertFalse("the pending blob is gone", pendingBlob.exists())
        }

    @Test
    fun theEraseDialogNamesTheLostNewKeyOnlyWhileARotationIsUnsettled() {
        assertFalse(eraseConfirmBody(pendingKey = false).contains(PENDING_KEY_DROPPED))
        val body = eraseConfirmBody(pendingKey = true)
        assertTrue(body.contains(PENDING_KEY_DROPPED))
        assertTrue(PENDING_KEY_DROPPED.contains("new key that is lost"))
        assertFalse(body.contains('\u2014'))
    }

    @Test
    fun theRestoreDialogWarnsAboutTheOnlyCopyOfTheNewKeyWhileABackupIsOwed() {
        val plain = restoreConfirmBody(backupOwed = false)
        val owed = restoreConfirmBody(backupOwed = true)
        assertFalse(plain.contains(RESTORE_OWED_WARNING))
        assertTrue(owed.startsWith(plain))
        assertTrue(owed.contains("only copy of the new key"))
        assertTrue(owed.contains("refuse"))
        assertFalse(owed.contains('\u2014'))
    }

    @Test
    fun theUnresolvedNoteIsTrueWhileUnpairedAndSaysEraseClearsIt() {
        val note = unresolvedNote(RotationStatus(unresolved = true))!!
        assertTrue(note.contains("same Mac"))
        assertTrue(note.contains("Erase"))
        assertFalse(note.contains("opens Settings"))
        assertNull(unresolvedNote(RotationStatus()))
    }

    @Test
    fun anUnreadableKeyStoreIsSaidSoInsteadOfBeingCalledAnUnfinishedRotation() {
        val note = unresolvedNote(RotationStatus(unresolved = true, keyStoreUnreadable = true))!!
        assertTrue(note.contains("could not be read"))
    }

    private companion object {
        const val PASS = "correct horse battery staple"
    }
}
