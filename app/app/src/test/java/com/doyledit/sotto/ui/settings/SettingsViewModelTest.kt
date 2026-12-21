// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.settings

import app.cash.turbine.test
import com.doyledit.sotto.settings.AppPreferencesStore
import com.doyledit.sotto.settings.FakePreferenceBackend
import com.doyledit.sotto.settings.LocalDataEraser
import com.doyledit.sotto.settings.TextSizeOption
import com.doyledit.sotto.settings.ThemeMode
import com.doyledit.sotto.storekey.ConfirmResult
import com.doyledit.sotto.storekey.ExportResult
import com.doyledit.sotto.storekey.FakeRotationState
import com.doyledit.sotto.storekey.IdentityKeyWrapper
import com.doyledit.sotto.storekey.KeyRotationController
import com.doyledit.sotto.storekey.ProbeResult
import com.doyledit.sotto.storekey.Readiness
import com.doyledit.sotto.storekey.RestoreResult
import com.doyledit.sotto.storekey.RotateResult
import com.doyledit.sotto.storekey.StoreKeyBackup
import com.doyledit.sotto.storekey.StoreKeyDeliverer
import com.doyledit.sotto.storekey.StoreRotationClient
import com.doyledit.sotto.storekey.StoreUnlockClient
import com.doyledit.sotto.storekey.UnlockResult
import com.doyledit.sotto.storekey.WrappedFileKeyVault
import com.doyledit.sotto.transport.MacPeerStore
import com.doyledit.sotto.voice.VoiceInputMode
import com.doyledit.sotto.voice.VoicePreferencesStore
import com.doyledit.sotto.voice.macstt.PreferenceMacTranscriptionPolicy
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.runCurrent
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

/**
 * The settings screen's state holder (issue #299): appearance, voice defaults, the relay
 * override, about, and the two destructive actions.
 *
 * The load-bearing rules under test: every preference edit is persisted immediately (settings
 * have no save button), a malformed relay is rejected without touching the stored one, and
 * neither destructive action runs until the user has confirmed the specific one they asked
 * for, since unpairing and erasing are not undoable.
 */
@OptIn(ExperimentalCoroutinesApi::class)
@Suppress("LargeClass") // one shared rig for one ViewModel; a split would copy the whole rig
class SettingsViewModelTest {
    @get:Rule
    val tmp = TemporaryFolder()

    private val dispatcher = StandardTestDispatcher()

    @Before
    fun setUp() {
        Dispatchers.setMain(dispatcher)
    }

    @After
    fun tearDown() {
        Dispatchers.resetMain()
    }

    private val appBackend = FakePreferenceBackend()
    private val chatBackend = FakePreferenceBackend()
    private val voiceBackend = FakePreferenceBackend()
    private val macBackend = FakePreferenceBackend()
    private val macSettings = PreferenceMacTranscriptionPolicy(macBackend)
    private val preferences = AppPreferencesStore(appBackend, chatBackend)
    private val voice = VoicePreferencesStore(voiceBackend)
    private val nodeId = "a".repeat(64)
    private val revoked = mutableListOf<String>()
    private var paired = true
    private var pairedPeerId: String? = "mac-a"

    // What the Mac answers to a key delivery, switchable mid-test.
    private var unlockResult = UnlockResult.KeyMismatch
    private var unlocks = 0
    private var readiness = Readiness.Locked
    private var gate: CompletableDeferred<Unit>? = null
    private val unlockClient =
        object : StoreUnlockClient {
            override suspend fun readiness(): Readiness {
                gate?.await()
                return readiness
            }

            override suspend fun unlock(keyB64: String): UnlockResult {
                unlocks++
                return unlockResult
            }
        }
    private lateinit var storeVault: WrappedFileKeyVault
    private lateinit var peerFile: File

    // The real backup derives on a non-test dispatcher, which virtual time cannot wait for.
    private val backup =
        object : StoreKeyBackup {
            override suspend fun export(
                passphrase: String,
                confirmation: String,
            ) = ExportResult.Ready("envelope", "digest")

            override suspend fun restore(
                envelope: String,
                passphrase: String,
            ) = RestoreResult.Restored
        }
    private lateinit var deliverer: StoreKeyDeliverer

    // The eraser runs for real over a temp files dir, and the peer is read back off the file it
    // deletes, so a test that asserts "no longer paired" is asserting the eraser actually ran.
    private fun viewModel(): SettingsViewModel {
        val filesDir = tmp.newFolder()
        peerFile = File(filesDir, "mac-peer.json")
        if (paired) peerFile.writeText("""{"nodeId":"$nodeId","relayUrl":"https://mac-relay.example.org"}""")
        // On the test dispatcher: a real IO thread under virtual time would let the deliverer's
        // 15 s deadline fire while the file read is still running.
        storeVault = WrappedFileKeyVault(File(filesDir, "store-key.enc"), IdentityKeyWrapper, ioDispatcher = dispatcher)
        deliverer = StoreKeyDeliverer(storeVault, unlockClient, peerId = { pairedPeerId })
        return SettingsViewModel(
            preferences = preferences,
            voice = voice,
            macTranscription = macSettings,
            eraser =
                LocalDataEraser(
                    filesDir = filesDir,
                    preferences = listOf(appBackend, chatBackend, voiceBackend, macBackend),
                    revoker = { revoked += it },
                ),
            pairedPeer = { MacPeerStore(peerFile).load() },
            about = AboutInfo(versionName = "0.9.1", versionCode = 12, packageName = "com.doyledit.sotto"),
            // The key-backup flow's rules have their own test; settings only folds its state in
            // and forwards its effects, so this is the vault-backed seam over a temp file.
            storeKeyBackup = backup,
            keyDelivery = deliverer,
            rotation =
                KeyRotationController(
                    vault = storeVault,
                    client =
                        object : StoreRotationClient {
                            override suspend fun rotate(
                                oldKeyB64: String,
                                newKeyB64: String,
                            ) = RotateResult.NotSent

                            override suspend fun confirm(keyB64: String) = ConfirmResult.Failed

                            override suspend fun probe(keyB64: String) = ProbeResult.Unknown
                        },
                    readiness = { Readiness.Unavailable },
                    deliverer = deliverer,
                    state = FakeRotationState(),
                    paired = { paired },
                ),
        )
    }

    @Test
    fun macTranscriptionIsOnByDefaultWithTheNoticeShowing() =
        runTest(dispatcher) {
            val subject = viewModel()
            assertTrue(subject.state.value.macTranscription)
            assertTrue(subject.state.value.macNoticeVisible)
        }

    @Test
    fun turningMacTranscriptionOffPersistsAndSurvivesRecreation() =
        runTest(dispatcher) {
            val subject = viewModel()
            subject.setMacTranscription(false)
            assertFalse(subject.state.value.macTranscription)
            assertFalse(macSettings.enabled())

            assertFalse(viewModel().state.value.macTranscription)

            subject.setMacTranscription(true)
            assertTrue(macSettings.enabled())
            assertTrue(subject.state.value.macTranscription)
        }

    @Test
    fun gotItHidesTheNoticeForGoodWithoutFlippingTheToggle() =
        runTest(dispatcher) {
            val subject = viewModel()
            subject.setMacTranscription(false)
            subject.acknowledgeMacNotice()
            assertFalse(subject.state.value.macNoticeVisible)
            assertFalse(subject.state.value.macTranscription)
            assertFalse(viewModel().state.value.macNoticeVisible)
        }

    @Test
    fun theToggleNeverNeedsTheNotice() =
        runTest(dispatcher) {
            val subject = viewModel()
            subject.setMacTranscription(false)
            subject.setMacTranscription(true)
            assertTrue(subject.state.value.macNoticeVisible)
        }

    @Test
    fun erasingEverythingBringsBackTheDefaultAndTheNotice() =
        runTest(dispatcher) {
            val subject = viewModel()
            subject.setMacTranscription(false)
            subject.acknowledgeMacNotice()

            subject.ask(DestructiveAction.ERASE)
            subject.confirm()
            advanceUntilIdle()

            assertTrue(subject.state.value.macTranscription)
            assertTrue(subject.state.value.macNoticeVisible)
            assertTrue(macSettings.enabled())
        }

    @Test
    fun aKeyMismatchReportedByTheDelivererShowsInTheSettingsState() =
        runTest(dispatcher) {
            val subject = viewModel()
            assertFalse(subject.state.value.keyMismatch)

            deliverer.ensureUnlocked()
            advanceUntilIdle()

            assertTrue(subject.state.value.keyMismatch)
        }

    @Test
    fun retryClearsTheMismatchAndRedeliversOnce() =
        runTest(dispatcher) {
            val subject = viewModel()
            deliverer.ensureUnlocked()
            advanceUntilIdle()
            assertEquals(1, unlocks)

            unlockResult = UnlockResult.Unlocked
            subject.retryKeyDelivery()
            advanceUntilIdle()

            assertEquals(2, unlocks)
            assertFalse(subject.state.value.keyMismatch)
        }

    @Test
    fun unpairingForgetsAHeldMismatchSoTheNextMacIsOfferedTheKey() =
        runTest(dispatcher) {
            val subject = viewModel()
            deliverer.ensureUnlocked()
            advanceUntilIdle()
            assertTrue(subject.state.value.keyMismatch)

            subject.ask(DestructiveAction.UNPAIR)
            subject.confirm()
            advanceUntilIdle()

            assertFalse(subject.state.value.keyMismatch)
        }

    @Test
    fun eraseEverythingForgetsAHeldMismatch() =
        runTest(dispatcher) {
            val subject = viewModel()
            deliverer.ensureUnlocked()
            advanceUntilIdle()
            assertTrue(subject.state.value.keyMismatch)

            subject.ask(DestructiveAction.ERASE)
            subject.confirm()
            advanceUntilIdle()

            assertFalse(subject.state.value.keyMismatch)
        }

    @Test
    fun rePairingToAnotherMacDropsTheHoldWhenSettingsResumes() =
        runTest(dispatcher) {
            val subject = viewModel()
            deliverer.ensureUnlocked()
            advanceUntilIdle()
            assertTrue(subject.state.value.keyMismatch)

            pairedPeerId = "mac-b"
            subject.refresh()
            advanceUntilIdle()

            assertFalse(subject.state.value.keyMismatch)
        }

    @Test
    fun retryShowsSendingThenTheResult() =
        runTest(dispatcher) {
            val subject = viewModel()
            deliverer.ensureUnlocked()
            advanceUntilIdle()
            assertNull(subject.state.value.keyRetry)

            unlockResult = UnlockResult.Unlocked
            val open = CompletableDeferred<Unit>()
            gate = open
            subject.retryKeyDelivery()
            runCurrent()
            assertEquals(KeyRetryStatus.SENDING, subject.state.value.keyRetry)
            open.complete(Unit)
            advanceUntilIdle()

            assertEquals(KeyRetryStatus.UNLOCKED, subject.state.value.keyRetry)
        }

    @Test
    fun retryAgainstAnUnreachableMacSaysSoRatherThanLookingFixed() =
        runTest(dispatcher) {
            val subject = viewModel()
            deliverer.ensureUnlocked()
            advanceUntilIdle()

            readiness = Readiness.Unavailable
            subject.retryKeyDelivery()
            advanceUntilIdle()

            assertEquals(KeyRetryStatus.NOT_REACHABLE, subject.state.value.keyRetry)
        }

    @Test
    fun retryThatTheMacRefusesAgainReportsTheMismatchStillStands() =
        runTest(dispatcher) {
            val subject = viewModel()
            deliverer.ensureUnlocked()
            advanceUntilIdle()

            subject.retryKeyDelivery()
            advanceUntilIdle()

            assertEquals(KeyRetryStatus.STILL_MISMATCHED, subject.state.value.keyRetry)
            assertTrue(subject.state.value.keyMismatch)
        }

    @Test
    fun aRetryResultIsClearedWhenARestoreChangesTheState() =
        runTest(dispatcher) {
            val subject = viewModel()
            deliverer.ensureUnlocked()
            subject.retryKeyDelivery()
            advanceUntilIdle()
            assertEquals(KeyRetryStatus.STILL_MISMATCHED, subject.state.value.keyRetry)

            // The Mac is unreachable, so the restore's own delivery unlocks nothing and bumps no
            // delivery count: only the restore callback can clear the line.
            readiness = Readiness.Unavailable
            subject.onKeyBackup(KeyBackupIntent.StartRestore)
            subject.onKeyBackup(KeyBackupIntent.FileChosen("envelope"))
            subject.onKeyBackup(KeyBackupIntent.PassphraseChanged(PASSPHRASE))
            subject.onKeyBackup(KeyBackupIntent.Submit)
            advanceUntilIdle()

            assertNull(subject.state.value.keyRetry)
        }

    @Test
    fun aRetryStillRunningWhenTheMacIsUnpairedDoesNotWriteItsResultAfterward() =
        runTest(dispatcher) {
            val subject = viewModel()
            deliverer.ensureUnlocked()
            advanceUntilIdle()
            val open = CompletableDeferred<Unit>()
            gate = open
            readiness = Readiness.Unavailable

            subject.retryKeyDelivery()
            runCurrent()
            assertEquals(KeyRetryStatus.SENDING, subject.state.value.keyRetry)
            subject.ask(DestructiveAction.UNPAIR)
            subject.confirm()
            runCurrent()
            open.complete(Unit)
            advanceUntilIdle()

            assertNull("the unpaired screen shows no result about the old Mac", subject.state.value.keyRetry)
        }

    @Test
    fun aRetryStillRunningWhenAKeyIsRestoredDoesNotWriteItsResultAfterward() =
        runTest(dispatcher) {
            val subject = viewModel()
            deliverer.ensureUnlocked()
            advanceUntilIdle()
            val open = CompletableDeferred<Unit>()
            gate = open
            readiness = Readiness.Unavailable

            subject.retryKeyDelivery()
            runCurrent()
            subject.onKeyBackup(KeyBackupIntent.StartRestore)
            subject.onKeyBackup(KeyBackupIntent.FileChosen("envelope"))
            subject.onKeyBackup(KeyBackupIntent.PassphraseChanged(PASSPHRASE))
            subject.onKeyBackup(KeyBackupIntent.Submit)
            runCurrent()
            open.complete(Unit)
            advanceUntilIdle()

            assertNull(subject.state.value.keyRetry)
        }

    @Test
    fun aClearBeforeTheRetryCoroutineEvenStartsStillDiscardsItsResult() =
        runTest(dispatcher) {
            val subject = viewModel()
            deliverer.ensureUnlocked()
            advanceUntilIdle()
            readiness = Readiness.Unavailable

            // The StandardTestDispatcher has not run the launched body yet: the epoch and the
            // Sending line must already belong to this tap, not to whenever the body runs.
            subject.retryKeyDelivery()
            assertEquals(KeyRetryStatus.SENDING, subject.state.value.keyRetry)
            peerFile.writeText("""{"nodeId":"${"b".repeat(64)}","relayUrl":"https://mac-relay.example.org"}""")
            subject.refresh()
            advanceUntilIdle()

            assertNull(subject.state.value.keyRetry)
        }

    @Test
    fun aRePairWhileARetryIsInFlightKeepsTheButtonBusyUntilThatRequestEnds() =
        runTest(dispatcher) {
            val subject = viewModel()
            deliverer.ensureUnlocked()
            advanceUntilIdle()
            val open = CompletableDeferred<Unit>()
            gate = open
            readiness = Readiness.Unavailable
            subject.retryKeyDelivery()
            runCurrent()

            peerFile.writeText("""{"nodeId":"${"b".repeat(64)}","relayUrl":"https://mac-relay.example.org"}""")
            subject.refresh()
            runCurrent()
            val stillSending = subject.state.value.keyRetry
            assertEquals("still sending: the old request is running", KeyRetryStatus.SENDING, stillSending)

            open.complete(Unit)
            advanceUntilIdle()
            assertNull("its result is about the old Mac, so it is discarded", subject.state.value.keyRetry)
        }

    @Test
    fun aRePairClearsTheRetryResultEvenWhenADeliveryAlreadyDroppedTheHold() =
        runTest(dispatcher) {
            val subject = viewModel()
            deliverer.ensureUnlocked()
            subject.retryKeyDelivery()
            advanceUntilIdle()
            assertEquals(KeyRetryStatus.STILL_MISMATCHED, subject.state.value.keyRetry)

            // After the re-pair, an on-connect delivery to the new Mac runs first and drops the
            // old hold; it reaches nothing, so it unlocks nothing.
            pairedPeerId = "mac-b"
            readiness = Readiness.Unavailable
            deliverer.ensureUnlocked()
            advanceUntilIdle()
            assertFalse(subject.state.value.keyMismatch)
            peerFile.writeText("""{"nodeId":"${"b".repeat(64)}","relayUrl":"https://mac-relay.example.org"}""")
            subject.refresh()
            advanceUntilIdle()

            assertNull(subject.state.value.keyRetry)
        }

    @Test
    fun aRetryResultIsClearedWhenARePairDropsTheHold() =
        runTest(dispatcher) {
            val subject = viewModel()
            deliverer.ensureUnlocked()
            subject.retryKeyDelivery()
            advanceUntilIdle()
            assertEquals(KeyRetryStatus.STILL_MISMATCHED, subject.state.value.keyRetry)

            pairedPeerId = "mac-b"
            subject.refresh()
            advanceUntilIdle()

            assertNull(subject.state.value.keyRetry)
        }

    @Test
    fun aRetryResultIsClearedWhenAnotherDeliveryUnlocksTheMac() =
        runTest(dispatcher) {
            val subject = viewModel()
            deliverer.ensureUnlocked()
            readiness = Readiness.Unavailable
            subject.retryKeyDelivery()
            advanceUntilIdle()
            assertEquals(KeyRetryStatus.NOT_REACHABLE, subject.state.value.keyRetry)

            readiness = Readiness.Locked
            unlockResult = UnlockResult.Unlocked
            deliverer.ensureUnlocked()
            advanceUntilIdle()

            assertNull(subject.state.value.keyRetry)
        }

    @Test
    fun aRetryResultIsClearedByUnpair() =
        runTest(dispatcher) {
            val subject = viewModel()
            deliverer.ensureUnlocked()
            subject.retryKeyDelivery()
            advanceUntilIdle()

            subject.ask(DestructiveAction.UNPAIR)
            subject.confirm()
            advanceUntilIdle()

            assertNull(subject.state.value.keyRetry)
        }

    @Test
    fun aRestoredNoticeIsNotShownBesideAMismatchTheRestoreDidNotFix() =
        runTest(dispatcher) {
            val subject = viewModel()
            deliverer.ensureUnlocked()
            advanceUntilIdle()

            // The restored key is refused too (a different wrong key).
            subject.onKeyBackup(KeyBackupIntent.StartRestore)
            subject.onKeyBackup(KeyBackupIntent.FileChosen("envelope"))
            subject.onKeyBackup(KeyBackupIntent.PassphraseChanged(PASSPHRASE))
            subject.onKeyBackup(KeyBackupIntent.Submit)
            advanceUntilIdle()

            assertTrue(subject.state.value.keyMismatch)
            assertNull(subject.state.value.keyBackup.notice)
        }

    @Test
    fun aRestoredKeyClearsTheMismatchAndRedelivers() =
        runTest(dispatcher) {
            val subject = viewModel()
            deliverer.ensureUnlocked()
            advanceUntilIdle()
            assertTrue(subject.state.value.keyMismatch)

            unlockResult = UnlockResult.Unlocked
            subject.onKeyBackup(KeyBackupIntent.StartRestore)
            subject.onKeyBackup(KeyBackupIntent.FileChosen("envelope"))
            subject.onKeyBackup(KeyBackupIntent.PassphraseChanged(PASSPHRASE))
            subject.onKeyBackup(KeyBackupIntent.Submit)
            advanceUntilIdle()

            assertEquals(KeyBackupNotice.RESTORED, subject.state.value.keyBackup.notice)
            assertFalse(subject.state.value.keyMismatch)
            assertEquals("the restored key was offered to the Mac", 2, unlocks)
        }

    @Test
    fun theKeyBackupPromptLandsInTheSettingsState() =
        runTest(dispatcher) {
            // The screen reads one state, so the backup prompt has to arrive in it rather than in
            // a second state holder the screen would have to collect on the side.
            val subject = viewModel()

            subject.onKeyBackup(KeyBackupIntent.StartExport)
            subject.onKeyBackup(KeyBackupIntent.PassphraseChanged("correct horse battery staple"))
            advanceUntilIdle()

            val prompt = subject.state.value.keyBackup.prompt
            assertEquals(KeyBackupMode.EXPORT, prompt?.mode)
            assertEquals("correct horse battery staple", prompt?.passphrase)
        }

    @Test
    fun theKeyBackupFileActionsArriveOnTheSettingsEffects() =
        runTest(dispatcher) {
            val subject = viewModel()

            subject.effects.test {
                subject.onKeyBackup(KeyBackupIntent.StartRestore)
                assertEquals(SettingsEffect.KeyBackup(KeyBackupEffect.PickFile), awaitItem())
            }
        }

    @Test
    fun aConfirmedWriteIsReportedInTheSettingsState() =
        runTest(dispatcher) {
            val subject = viewModel()

            subject.onKeyBackup(KeyBackupIntent.SaveResult(saved = true))
            advanceUntilIdle()

            assertEquals(KeyBackupNotice.EXPORTED, subject.state.value.keyBackup.notice)
        }

    @Test
    fun openingSettingsShowsThePairedMacAndTheStoredPreferences() =
        runTest(dispatcher) {
            preferences.setTheme(ThemeMode.TRUE_BLACK)

            val state = viewModel().state.value

            assertTrue(state.paired)
            assertEquals(nodeId, state.macNodeId)
            assertEquals(ThemeMode.TRUE_BLACK, state.preferences.theme)
            assertEquals("0.9.1", state.about.versionName)
        }

    @Test
    fun aboutLinksThePrivacyPolicyOnTheProjectSite() =
        runTest(dispatcher) {
            val state = viewModel().state.value

            assertEquals("https://sotto.doyled-it.com/privacy.html", state.about.privacyPolicyUrl)
        }

    @Test
    fun anUnpairedPhoneSaysSoRatherThanNamingAMac() =
        runTest(dispatcher) {
            paired = false

            val state = viewModel().state.value

            assertFalse(state.paired)
            assertNull(state.macNodeId)
        }

    @Test
    fun theRelayHintShownIsTheOneTheMacAdvertisedNotTheOverride() =
        runTest(dispatcher) {
            // Clearing the override has to mean something, so the field's hint must name the
            // Mac's own relay rather than echoing the value the user is about to remove.
            preferences.setRelayUrl("https://pinned-relay.example.org")

            assertEquals("https://mac-relay.example.org", viewModel().state.value.macRelayUrl)
        }

    @Test
    fun aThemeChoiceIsPersistedAndReflectedImmediately() =
        runTest(dispatcher) {
            val subject = viewModel()

            subject.setTheme(ThemeMode.TRUE_BLACK)
            advanceUntilIdle()

            assertEquals(ThemeMode.TRUE_BLACK, subject.state.value.preferences.theme)
            assertEquals(ThemeMode.TRUE_BLACK, preferences.state.value.theme)
        }

    @Test
    fun aTextSizeChoiceIsPersistedAndReflectedImmediately() =
        runTest(dispatcher) {
            val subject = viewModel()

            subject.setTextSize(TextSizeOption.LARGE)
            advanceUntilIdle()

            assertEquals(TextSizeOption.LARGE, subject.state.value.textSize)
            assertEquals(TextSizeOption.LARGE.scale, preferences.state.value.textScale, 0f)
        }

    @Test
    fun aVoiceDefaultIsPersistedAndReflectedImmediately() =
        runTest(dispatcher) {
            val subject = viewModel()

            subject.setVoice(voice.state.value.copy(mode = VoiceInputMode.PUSH_TO_TALK))
            advanceUntilIdle()

            assertEquals(VoiceInputMode.PUSH_TO_TALK, subject.state.value.voice.mode)
            assertEquals(VoiceInputMode.PUSH_TO_TALK, voice.state.value.mode)
        }

    @Test
    fun theRelayFieldStartsFromTheStoredOverride() =
        runTest(dispatcher) {
            preferences.setRelayUrl("https://relay.example.org")

            assertEquals("https://relay.example.org", viewModel().state.value.relayInput)
        }

    @Test
    fun savingAValidRelayNormalizesAndStoresIt() =
        runTest(dispatcher) {
            val subject = viewModel()

            subject.onRelayInputChange("  https://relay.example.org  ")
            subject.saveRelay()
            advanceUntilIdle()

            assertEquals("https://relay.example.org", preferences.state.value.relayUrl)
            assertFalse(subject.state.value.relayInvalid)
            assertTrue(subject.state.value.relaySaved)
        }

    @Test
    fun savingABlankRelayReturnsToTheDefaultRelays() =
        runTest(dispatcher) {
            preferences.setRelayUrl("https://relay.example.org")
            val subject = viewModel()

            subject.onRelayInputChange("   ")
            subject.saveRelay()
            advanceUntilIdle()

            assertNull(preferences.state.value.relayUrl)
        }

    @Test
    fun aMalformedRelayIsRejectedWithoutTouchingTheStoredOne() =
        runTest(dispatcher) {
            preferences.setRelayUrl("https://relay.example.org")
            val subject = viewModel()

            subject.onRelayInputChange("relay.example.org")
            subject.saveRelay()
            advanceUntilIdle()

            assertTrue(subject.state.value.relayInvalid)
            assertFalse(subject.state.value.relaySaved)
            assertEquals("https://relay.example.org", preferences.state.value.relayUrl)
        }

    @Test
    fun editingTheRelayClearsTheLastResult() =
        runTest(dispatcher) {
            val subject = viewModel()

            subject.onRelayInputChange("nonsense")
            subject.saveRelay()
            advanceUntilIdle()
            subject.onRelayInputChange("https://relay.example.org")

            assertFalse(subject.state.value.relayInvalid)
            assertFalse(subject.state.value.relaySaved)
        }

    @Test
    fun unpairingRunsOnlyOnceTheUserConfirmsIt() =
        runTest(dispatcher) {
            val subject = viewModel()

            subject.ask(DestructiveAction.UNPAIR)
            advanceUntilIdle()
            assertEquals(DestructiveAction.UNPAIR, subject.state.value.confirming)
            assertTrue("nothing happens until the user confirms", subject.state.value.paired)
            assertTrue(revoked.isEmpty())

            subject.confirm()
            advanceUntilIdle()

            assertNull(subject.state.value.confirming)
            assertFalse(subject.state.value.paired)
            assertEquals("the Mac's trust is revoked, not just forgotten", listOf(nodeId), revoked)
        }

    @Test
    fun dismissingTheConfirmationLeavesEverythingInPlace() =
        runTest(dispatcher) {
            val subject = viewModel()

            subject.ask(DestructiveAction.ERASE)
            subject.dismiss()
            advanceUntilIdle()

            assertNull(subject.state.value.confirming)
            assertTrue(subject.state.value.paired)
            assertEquals(0, appBackend.clears)
            assertTrue(revoked.isEmpty())
        }

    @Test
    fun erasingClearsEveryStoreAndSendsTheUserBackToOnboarding() =
        runTest(dispatcher) {
            preferences.setTheme(ThemeMode.TRUE_BLACK)
            val subject = viewModel()

            subject.effects.test {
                subject.ask(DestructiveAction.ERASE)
                subject.confirm()
                advanceUntilIdle()

                assertEquals(SettingsEffect.Erased, awaitItem())
            }
            assertEquals(1, appBackend.clears)
            assertEquals(1, voiceBackend.clears)
            assertFalse(subject.state.value.paired)
            // The stores are process singletons: without a reload they would keep serving the
            // preferences whose files were just cleared.
            assertEquals(ThemeMode.NEAR_BLACK, subject.state.value.preferences.theme)
        }

    @Test
    fun switchingTheWakeWordOffAsksTheScreenToStopTheMicrophoneService() =
        runTest(dispatcher) {
            voice.update(voice.state.value.copy(wakeWord = true))
            val subject = viewModel()

            subject.effects.test {
                subject.setVoice(voice.state.value.copy(wakeWord = false))
                advanceUntilIdle()

                assertEquals(SettingsEffect.WakeWordChanged(false), awaitItem())
            }
        }

    @Test
    fun aVoiceChangeThatLeavesTheWakeWordAloneAsksForNothing() =
        runTest(dispatcher) {
            val subject = viewModel()

            subject.effects.test {
                subject.setVoice(voice.state.value.copy(mode = VoiceInputMode.PUSH_TO_TALK))
                advanceUntilIdle()

                expectNoEvents()
            }
        }

    @Test
    fun erasingWithTheWakeWordOnAlsoStopsTheMicrophoneService() =
        runTest(dispatcher) {
            voice.update(voice.state.value.copy(wakeWord = true))
            val subject = viewModel()

            subject.effects.test {
                subject.ask(DestructiveAction.ERASE)
                subject.confirm()
                advanceUntilIdle()

                assertEquals(SettingsEffect.WakeWordChanged(false), awaitItem())
                assertEquals(SettingsEffect.Erased, awaitItem())
            }
        }
}

private const val PASSPHRASE = "correct horse battery staple"
