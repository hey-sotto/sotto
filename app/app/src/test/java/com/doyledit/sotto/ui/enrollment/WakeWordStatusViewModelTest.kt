// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.enrollment

import app.cash.turbine.test
import com.doyledit.sotto.settings.FakePreferenceBackend
import com.doyledit.sotto.voice.VoicePreferences
import com.doyledit.sotto.voice.VoicePreferencesStore
import com.doyledit.sotto.voice.enroll.VoiceprintVault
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
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import kotlin.math.sqrt

/**
 * The wake-word status screen's ViewModel (issue #390): the persistent view of the calibration.
 * The rules that matter: it rebuilds the distinctiveness from the stored voiceprint without
 * re-recording, voice match cannot be turned on without an enrolled voiceprint, and every change
 * that affects the running loop re-arms the service.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class WakeWordStatusViewModelTest {
    private val dispatcher = StandardTestDispatcher()

    @Before
    fun setUp() {
        Dispatchers.setMain(dispatcher)
    }

    @After
    fun tearDown() {
        Dispatchers.resetMain()
    }

    private class FakeVault(var set: Array<FloatArray>?) : VoiceprintVault {
        override fun load(): Array<FloatArray>? = set

        override fun save(set: Array<FloatArray>) {
            this.set = set
        }

        override fun clear() {
            set = null
        }
    }

    private fun unit(vararg xs: Float): FloatArray {
        var norm = 0f
        for (x in xs) norm += x * x
        val mag = sqrt(norm)
        return FloatArray(xs.size) { xs[it] / mag }
    }

    private fun store(prefs: VoicePreferences): VoicePreferencesStore =
        VoicePreferencesStore(FakePreferenceBackend()).apply { update(prefs) }

    private fun viewModel(
        prefs: VoicePreferences = VoicePreferences(),
        voiceprint: Array<FloatArray>? = null,
        references: Array<FloatArray>? = arrayOf(unit(0f, 1f, 0f), unit(0f, 0f, 1f)),
    ): Pair<WakeWordStatusViewModel, VoicePreferencesStore> {
        val prefsStore = store(prefs)
        val vm =
            WakeWordStatusViewModel(
                preferences = prefsStore,
                voiceprints = FakeVault(voiceprint),
                references = references,
                ioDispatcher = dispatcher,
            )
        return vm to prefsStore
    }

    @Test
    fun anEnrolledCalibrationIsRebuiltForTheChart() =
        runTest(dispatcher) {
            val (vm, _) =
                viewModel(
                    prefs =
                        VoicePreferences(
                            wakeWord = true,
                            voiceMatchEnabled = true,
                            voiceMatchSelfConsistency = 0.9f,
                        ),
                    voiceprint = arrayOf(unit(1f, 0f, 0f)),
                )
            advanceUntilIdle()

            val s = vm.state.value
            assertFalse(s.loading)
            assertTrue(s.enrolled)
            assertTrue(s.wakeWordOn)
            assertNotNull("chart data rebuilt from the stored voiceprint", s.distinctiveness)
            assertTrue(s.distinctiveness!!.referenceScores.isNotEmpty())
        }

    @Test
    fun withNoVoiceprintThereIsNoChartAndVoiceMatchCannotTurnOn() =
        runTest(dispatcher) {
            val (vm, _) = viewModel(voiceprint = null)
            advanceUntilIdle()
            assertFalse(vm.state.value.enrolled)
            assertNull(vm.state.value.distinctiveness)

            vm.onToggleVoiceMatch(true)

            assertFalse("voice match must not turn on without a voiceprint", vm.state.value.voiceMatchEnabled)
        }

    @Test
    fun togglingVoiceMatchPersistsAndReArms() =
        runTest(dispatcher) {
            val (vm, prefs) =
                viewModel(
                    prefs = VoicePreferences(wakeWord = true, voiceMatchSelfConsistency = 0.9f),
                    voiceprint = arrayOf(unit(1f, 0f, 0f)),
                )
            advanceUntilIdle()

            vm.effects.test {
                vm.onToggleVoiceMatch(true)
                assertEquals(WakeWordStatusEffect.ReArm(wakeWordOn = true), awaitItem())
            }
            assertTrue(vm.state.value.voiceMatchEnabled)
            assertTrue(prefs.state.value.voiceMatchEnabled)
        }

    @Test
    fun togglingTheWakeWordPersistsAndReArms() =
        runTest(dispatcher) {
            val (vm, prefs) = viewModel(prefs = VoicePreferences(wakeWord = false))
            advanceUntilIdle()

            vm.effects.test {
                vm.onToggleWakeWord(true)
                assertEquals(WakeWordStatusEffect.ReArm(wakeWordOn = true), awaitItem())
            }
            assertTrue(prefs.state.value.wakeWord)
        }
}
