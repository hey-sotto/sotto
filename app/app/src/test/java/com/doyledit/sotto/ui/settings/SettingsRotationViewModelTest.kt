// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.settings

import com.doyledit.sotto.settings.AppPreferencesStore
import com.doyledit.sotto.settings.FakePreferenceBackend
import com.doyledit.sotto.settings.LocalDataEraser
import com.doyledit.sotto.storekey.ConfirmResult
import com.doyledit.sotto.storekey.ExportResult
import com.doyledit.sotto.storekey.FakeRotationState
import com.doyledit.sotto.storekey.KeyRotationController
import com.doyledit.sotto.storekey.Readiness
import com.doyledit.sotto.storekey.RestoreResult
import com.doyledit.sotto.storekey.RotateResult
import com.doyledit.sotto.storekey.RotatingFakeVault
import com.doyledit.sotto.storekey.RotationOutcome
import com.doyledit.sotto.storekey.ScriptedUnlockClient
import com.doyledit.sotto.storekey.StoreKeyBackup
import com.doyledit.sotto.storekey.StoreKeyDeliverer
import com.doyledit.sotto.storekey.StoreRotationClient
import com.doyledit.sotto.transport.MacPeerStore
import com.doyledit.sotto.voice.VoicePreferencesStore
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.test.setMain
import org.junit.After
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
    }

    private val client = Client()
    private val state = FakeRotationState()
    private val vault = RotatingFakeVault()
    private var readiness = Readiness.Ready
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
            ) = ExportResult.Ready("envelope")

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
            KeyRotationController(
                vault = vault,
                client = client,
                readiness = { readiness },
                deliverer = deliverer,
                state = state,
                paired = { MacPeerStore(peerFile).load() != null },
            )
        return SettingsViewModel(
            preferences = AppPreferencesStore(appBackend, chatBackend),
            voice = VoicePreferencesStore(voiceBackend),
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

            subject.onKeyBackup(KeyBackupIntent.SaveResult(saved = true))
            advanceUntilIdle()

            assertFalse(subject.state.value.rotation.backupOwed)
            assertFalse(state.backupOwed)
        }

    @Test
    fun aFailedBackupWriteLeavesTheBackupOwed() =
        runTest(dispatcher) {
            val subject = viewModel()
            subject.rotateKey()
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
}
