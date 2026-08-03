// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.enrollment

import app.cash.turbine.test
import com.doyledit.sotto.settings.FakePreferenceBackend
import com.doyledit.sotto.voice.VoicePreferencesStore
import com.doyledit.sotto.voice.enroll.EnrollmentSession
import com.doyledit.sotto.voice.enroll.EnrollmentSignal
import com.doyledit.sotto.voice.enroll.VoiceprintVault
import com.doyledit.sotto.voice.oww.WakeWordCalibration
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.flow
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.test.setMain
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

/**
 * The wake-word enrollment ViewModel (issue #390). The capture is device-only behind a fake
 * session here; what is pinned is everything the ViewModel does with the signals: asking for the
 * microphone, counting utterances to a calibrated threshold, making voice match available only
 * when embeddings arrive, and persisting the right thing on accept (with the voiceprint saved
 * only when voice match is kept).
 */
@OptIn(ExperimentalCoroutinesApi::class)
class WakeWordEnrollmentViewModelTest {
    private val dispatcher = StandardTestDispatcher()

    @Before
    fun setUp() {
        Dispatchers.setMain(dispatcher)
    }

    @After
    fun tearDown() {
        Dispatchers.resetMain()
    }

    private class FakeVault : VoiceprintVault {
        var saved: Array<FloatArray>? = null

        override fun load(): Array<FloatArray>? = saved

        override fun save(set: Array<FloatArray>) {
            saved = set
        }

        override fun clear() {
            saved = null
        }
    }

    private fun session(signals: List<EnrollmentSignal>) = EnrollmentSession { flow { signals.forEach { emit(it) } } }

    // One captured utterance is now two signals: an immediate Captured (flash + progress) and the
    // Embedded that follows once the voiceprint computes off the capture loop.
    private fun captured(
        peak: Float,
        embeddings: List<FloatArray> = emptyList(),
    ) = listOf(EnrollmentSignal.Captured(peak), EnrollmentSignal.Embedded(embeddings))

    private fun model(
        signals: List<EnrollmentSignal> = emptyList(),
        micGranted: Boolean = true,
        preferences: VoicePreferencesStore = VoicePreferencesStore(FakePreferenceBackend()),
        vault: VoiceprintVault = FakeVault(),
        target: Int = TARGET,
    ) = WakeWordEnrollmentViewModel(
        session = session(signals),
        preferences = preferences,
        voiceprints = vault,
        micGranted = { micGranted },
        target = target,
        clock = { NOW },
        ioDispatcher = dispatcher,
    )

    @Test
    fun startingWithoutTheMicrophoneAsksForIt() =
        runTest(dispatcher) {
            val vm = model(micGranted = false)

            vm.effects.test {
                vm.onStart()
                assertEquals(EnrollmentEffect.RequestMicPermission, awaitItem())
            }
            assertEquals(EnrollmentPhase.Intro, vm.state.value.phase)
            assertFalse(vm.state.value.micGranted)
        }

    @Test
    fun capturingTheTargetUtterancesCompletesAndCalibrates() =
        runTest(dispatcher) {
            val peaks = listOf(0.3f, 0.4f, 0.5f, 0.45f, 0.55f)
            val vm = model(peaks.flatMap { captured(it) })

            vm.onStart()
            advanceUntilIdle()

            assertEquals(EnrollmentPhase.Complete, vm.state.value.phase)
            assertEquals(peaks.size, vm.state.value.captured)
            assertEquals(WakeWordCalibration.recommend(peaks), vm.state.value.recommendedThreshold, 0f)
        }

    @Test
    fun embeddingsMakeVoiceMatchAvailable() =
        runTest(dispatcher) {
            val vm = model(List(TARGET) { captured(0.4f, listOf(floatArrayOf(1f, 0f))) }.flatten())

            vm.onStart()
            advanceUntilIdle()

            assertTrue(vm.state.value.voiceMatchAvailable)
        }

    @Test
    fun withNoSpeakerModelVoiceMatchStaysUnavailable() =
        runTest(dispatcher) {
            val vm = model(List(TARGET) { captured(0.4f) }.flatten())

            vm.onStart()
            advanceUntilIdle()

            assertFalse(vm.state.value.voiceMatchAvailable)
        }

    @Test
    fun acceptEnablesTheWakeWordAndSavesTheVoiceprint() =
        runTest(dispatcher) {
            val prefs = VoicePreferencesStore(FakePreferenceBackend())
            val vault = FakeVault()
            val vm =
                model(
                    List(TARGET) { captured(0.4f, listOf(floatArrayOf(1f, 0f))) }.flatten(),
                    preferences = prefs,
                    vault = vault,
                )
            vm.onStart()
            advanceUntilIdle()

            vm.effects.test {
                vm.onAccept()
                assertEquals(EnrollmentEffect.Applied(wakeWordEnabled = true), awaitItem())
            }

            assertTrue(prefs.state.value.wakeWord)
            assertTrue(prefs.state.value.voiceMatchEnabled)
            assertEquals(vm.state.value.recommendedThreshold, prefs.state.value.wakeThreshold, 0f)
            assertNotNull(vault.saved)
        }

    @Test
    fun acceptWithVoiceMatchOffDoesNotSaveAVoiceprint() =
        runTest(dispatcher) {
            val prefs = VoicePreferencesStore(FakePreferenceBackend())
            val vault = FakeVault()
            val vm =
                model(
                    List(TARGET) { captured(0.4f, listOf(floatArrayOf(1f, 0f))) }.flatten(),
                    preferences = prefs,
                    vault = vault,
                )
            vm.onStart()
            advanceUntilIdle()
            vm.onToggleVoiceMatch(false)

            vm.effects.test {
                vm.onAccept()
                assertEquals(EnrollmentEffect.Applied(wakeWordEnabled = true), awaitItem())
            }

            assertNull(vault.saved)
            assertFalse(prefs.state.value.voiceMatchEnabled)
        }

    @Test
    fun aVoiceprintSaveFailureLeavesVoiceMatchOffButKeepsTheThreshold() =
        runTest(dispatcher) {
            val prefs = VoicePreferencesStore(FakePreferenceBackend())
            val throwingVault =
                object : VoiceprintVault {
                    override fun load(): Array<FloatArray>? = null

                    override fun save(set: Array<FloatArray>) = error("storage failed")

                    override fun clear() = Unit
                }
            val vm =
                model(
                    List(TARGET) { captured(0.4f, listOf(floatArrayOf(1f, 0f))) }.flatten(),
                    preferences = prefs,
                    vault = throwingVault,
                )
            vm.onStart()
            advanceUntilIdle()

            vm.effects.test {
                vm.onAccept()
                assertEquals(EnrollmentEffect.Applied(wakeWordEnabled = true), awaitItem())
            }

            // The save threw, so voice match stays off; the wake word and its threshold still apply.
            assertTrue(prefs.state.value.wakeWord)
            assertFalse(prefs.state.value.voiceMatchEnabled)
            assertEquals(vm.state.value.recommendedThreshold, prefs.state.value.wakeThreshold, 0f)
        }

    @Test
    fun advancedModeDoesNotEnrollAVoiceprint() =
        runTest(dispatcher) {
            val prefs = VoicePreferencesStore(FakePreferenceBackend())
            val vault = FakeVault()
            val vm =
                model(
                    List(TARGET) { captured(0.4f, listOf(floatArrayOf(1f, 0f))) }.flatten(),
                    preferences = prefs,
                    vault = vault,
                )
            vm.onToggleAdvanced(true)
            vm.onStart()
            advanceUntilIdle()
            vm.onManualThreshold(0.4f)

            vm.effects.test {
                vm.onAccept()
                assertEquals(EnrollmentEffect.Applied(wakeWordEnabled = true), awaitItem())
            }

            // Advanced mode tunes the threshold only; it must not silently register a voiceprint
            // (the UI never showed the voice-match toggle or a distinctiveness reading there).
            assertNull(vault.saved)
            assertFalse(prefs.state.value.voiceMatchEnabled)
            assertEquals(0.4f, prefs.state.value.wakeThreshold, 1e-4f)
        }

    @Test
    fun advancedModeSavesTheManualThreshold() =
        runTest(dispatcher) {
            val prefs = VoicePreferencesStore(FakePreferenceBackend())
            val vm = model(listOf(EnrollmentSignal.Score(0.2f, 0.2f, true)), preferences = prefs)
            vm.onToggleAdvanced(true)
            vm.onStart()
            advanceUntilIdle()
            vm.onManualThreshold(0.4f)
            assertTrue(vm.state.value.canSave)

            vm.effects.test {
                vm.onAccept()
                assertEquals(EnrollmentEffect.Applied(wakeWordEnabled = true), awaitItem())
            }

            assertEquals(0.4f, prefs.state.value.wakeThreshold, 1e-4f)
        }

    @Test
    fun scoresPopulateTheTraceAndLiveScore() =
        runTest(dispatcher) {
            val vm =
                model(
                    listOf(
                        EnrollmentSignal.Score(0.1f, 0.1f, true),
                        EnrollmentSignal.Score(0.6f, 0.6f, true),
                    ),
                )

            vm.onStart()
            advanceUntilIdle()

            // Scores feed the fast graph flow (kept out of the UiState so they do not recompose).
            assertEquals(listOf(0.1f, 0.6f), vm.graph.value.trace)
            assertEquals(0.6f, vm.graph.value.liveScore, 0f)
        }

    @Test
    fun aFailedCaptureSurfacesTheError() =
        runTest(dispatcher) {
            val vm = model(listOf(EnrollmentSignal.Failed("microphone gone")))

            vm.onStart()
            advanceUntilIdle()

            assertEquals("microphone gone", vm.state.value.error)
        }

    @Test
    fun redoClearsTheProgress() =
        runTest(dispatcher) {
            // The first capture completes; a redo's fresh capture here produces nothing, so the
            // reset (back to zero, no stale voiceprint) is observable rather than re-populated.
            val firstRun = List(TARGET) { captured(0.4f, listOf(floatArrayOf(1f, 0f))) }.flatten()
            var runs = 0
            val vm =
                WakeWordEnrollmentViewModel(
                    session = EnrollmentSession { flow { if (runs++ == 0) firstRun.forEach { emit(it) } } },
                    preferences = VoicePreferencesStore(FakePreferenceBackend()),
                    voiceprints = FakeVault(),
                    micGranted = { true },
                    target = TARGET,
                    clock = { NOW },
                    ioDispatcher = dispatcher,
                )
            vm.onStart()
            advanceUntilIdle()
            assertEquals(EnrollmentPhase.Complete, vm.state.value.phase)

            vm.onRedo()
            advanceUntilIdle()

            // Redo awaits teardown, resets, and opens a fresh capture (empty here), so progress is
            // back to zero with no stale voiceprint state and the loop is listening again.
            assertEquals(0, vm.state.value.captured)
            assertFalse(vm.state.value.voiceMatchAvailable)
            assertEquals(EnrollmentPhase.Listening, vm.state.value.phase)
        }

    private companion object {
        const val TARGET = 5
        const val NOW = 1_000L
    }
}
