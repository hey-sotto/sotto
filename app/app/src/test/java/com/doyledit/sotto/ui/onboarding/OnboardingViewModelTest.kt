// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.onboarding

import androidx.lifecycle.SavedStateHandle
import app.cash.turbine.test
import com.doyledit.sotto.tools.ShizukuGrantState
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
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

/**
 * The first-run flow's state machine (issue #298): welcome, permission priming for the
 * microphone, the optional wake-word enrollment (#390), notifications, the notification listener,
 * and Shizuku, then guided pairing.
 *
 * The load-bearing rules under test: every step is skippable (the design's default-deny
 * posture means priming explains and offers, it never walls the user in), a grant the phone
 * already holds is never asked for twice, a denial keeps the user on the step rather than
 * silently moving on, and onboarding is only recorded complete when the user reaches the end.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class OnboardingViewModelTest {
    private val dispatcher = StandardTestDispatcher()

    @Before
    fun setUp() {
        Dispatchers.setMain(dispatcher)
    }

    @After
    fun tearDown() {
        Dispatchers.resetMain()
    }

    private class RecordingCompletion : OnboardingCompletion {
        var completions = 0

        override fun isComplete(): Boolean = completions > 0

        override fun markComplete() {
            completions++
        }
    }

    private class FakeShizuku : ShizukuGrantRequest {
        var requests = 0

        override suspend fun request() {
            requests++
        }
    }

    private fun viewModel(
        grants: OnboardingGrants = OnboardingGrants(),
        completion: OnboardingCompletion = RecordingCompletion(),
        shizuku: ShizukuGrantRequest = FakeShizuku(),
        savedState: SavedStateHandle = SavedStateHandle(),
        sdkInt: Int = TIRAMISU,
    ): Pair<OnboardingViewModel, MutableGrants> {
        val mutable = MutableGrants(grants)
        return OnboardingViewModel(completion, mutable, shizuku, savedState, sdkInt) to mutable
    }

    private class MutableGrants(var grants: OnboardingGrants) : OnboardingGrantProbe {
        override fun read(): OnboardingGrants = grants
    }

    @Test
    fun startsOnWelcomeWithEveryPrimedStepAhead() {
        val (model, _) = viewModel()

        assertEquals(OnboardingStep.Welcome, model.state.value.step)
        assertEquals(
            listOf(
                OnboardingStep.Welcome,
                OnboardingStep.Microphone,
                OnboardingStep.WakeWord,
                OnboardingStep.Notifications,
                OnboardingStep.NotificationListener,
                OnboardingStep.Shizuku,
                OnboardingStep.Pairing,
                OnboardingStep.Done,
            ),
            model.state.value.steps,
        )
    }

    @Test
    fun welcomeAdvancesWithoutAskingForAnything() =
        runTest(dispatcher) {
            val (model, _) = viewModel()

            model.effects.test {
                model.onPrimary()
                expectNoEvents()
            }
            assertEquals(OnboardingStep.Microphone, model.state.value.step)
        }

    @Test
    fun theMicrophoneStepAsksForRecordAudio() =
        runTest(dispatcher) {
            val (model, _) = viewModel()
            model.onPrimary()

            model.effects.test {
                model.onPrimary()
                assertEquals(
                    OnboardingEffect.RequestPermission(OnboardingPermissions.MICROPHONE),
                    awaitItem(),
                )
            }
            // Asking does not advance: the answer arrives asynchronously, in refresh().
            assertEquals(OnboardingStep.Microphone, model.state.value.step)
            assertTrue(model.state.value.asking)
        }

    @Test
    fun aGrantedMicrophoneCarriesTheFlowForward() {
        val (model, probe) = viewModel()
        model.onPrimary()
        model.onPrimary()

        probe.grants = OnboardingGrants(microphone = true)
        model.refresh()

        assertEquals(OnboardingStep.WakeWord, model.state.value.step)
        assertFalse(model.state.value.declined)
    }

    @Test
    fun aDeniedMicrophoneKeepsTheUserOnTheStepAndSaysSo() {
        val (model, _) = viewModel()
        model.onPrimary()
        model.onPrimary()

        model.refresh()

        assertEquals(OnboardingStep.Microphone, model.state.value.step)
        assertTrue(model.state.value.declined)
        assertFalse(model.state.value.asking)
    }

    @Test
    fun aGrantAlreadyHeldContinuesInsteadOfPromptingAgain() =
        runTest(dispatcher) {
            val (model, _) = viewModel(grants = OnboardingGrants(microphone = true))
            model.onPrimary()

            model.effects.test {
                model.onPrimary()
                expectNoEvents()
            }
            assertEquals(OnboardingStep.WakeWord, model.state.value.step)
        }

    @Test
    fun theWakeWordStepOpensEnrollment() =
        runTest(dispatcher) {
            val (model, _) = viewModel()
            model.onPrimary()
            model.onSkip()
            assertEquals(OnboardingStep.WakeWord, model.state.value.step)

            model.effects.test {
                model.onPrimary()
                assertEquals(OnboardingEffect.OpenEnrollment, awaitItem())
            }
            // Enrollment is a separate screen; asking, not advancing, until it comes back on.
            assertEquals(OnboardingStep.WakeWord, model.state.value.step)
            assertTrue(model.state.value.asking)
        }

    @Test
    fun anEnabledWakeWordCarriesTheFlowForward() {
        val (model, probe) = viewModel()
        model.onPrimary()
        model.onSkip()
        model.onPrimary()

        // Enrollment turned the wake word on; the return re-probe carries the optional step past.
        probe.grants = OnboardingGrants(wakeWordEnabled = true)
        model.refresh()

        assertEquals(OnboardingStep.Notifications, model.state.value.step)
    }

    @Test
    fun everyStepIsSkippableWithoutGrantingAnything() =
        runTest(dispatcher) {
            val (model, _) = viewModel()
            model.onPrimary()

            model.effects.test {
                model.onSkip()
                expectNoEvents()
            }
            assertEquals(OnboardingStep.WakeWord, model.state.value.step)
            assertFalse(model.state.value.grants.microphone)
        }

    @Test
    fun preTiramisuDropsThePostNotificationsStep() {
        val (model, _) = viewModel(sdkInt = OREO)

        assertFalse(OnboardingStep.Notifications in model.state.value.steps)
        model.onPrimary()
        model.onSkip()
        model.onSkip()

        assertEquals(OnboardingStep.NotificationListener, model.state.value.step)
    }

    @Test
    fun theListenerStepSendsTheUserToSystemSettings() =
        runTest(dispatcher) {
            val (model, _) = viewModel(sdkInt = OREO)
            model.onPrimary()
            model.onSkip()
            model.onSkip()

            model.effects.test {
                model.onPrimary()
                assertEquals(OnboardingEffect.OpenNotificationListenerSettings, awaitItem())
            }
        }

    @Test
    fun aListenerEnabledInSettingsIsPickedUpOnReturn() {
        val (model, probe) = viewModel(sdkInt = OREO)
        model.onPrimary()
        model.onSkip()
        model.onSkip()
        model.onPrimary()

        probe.grants = OnboardingGrants(notificationListener = true)
        model.refresh()

        assertEquals(OnboardingStep.Shizuku, model.state.value.step)
    }

    @Test
    fun shizukuUnavailableMovesOnWithoutPrompting() =
        runTest(dispatcher) {
            // No binder means there is nothing to prompt against; the step explains the
            // elevated tier and steps aside rather than dead-ending on a disabled button.
            val shizuku = FakeShizuku()
            val (model, _) = viewModel(shizuku = shizuku, sdkInt = OREO)
            repeat(4) { model.onSkip() }

            assertEquals(OnboardingStep.Shizuku, model.state.value.step)
            model.onPrimary()
            advanceUntilIdle()

            assertEquals(0, shizuku.requests)
            assertEquals(OnboardingStep.Pairing, model.state.value.step)
        }

    @Test
    fun shizukuRunningButNotGrantedRequestsTheGrant() =
        runTest(dispatcher) {
            val shizuku = FakeShizuku()
            val (model, probe) =
                viewModel(
                    grants = OnboardingGrants(shizuku = ShizukuGrantState.NotGranted),
                    shizuku = shizuku,
                    sdkInt = OREO,
                )
            repeat(4) { model.onSkip() }

            probe.grants = OnboardingGrants(shizuku = ShizukuGrantState.Granted)
            model.onPrimary()
            advanceUntilIdle()

            assertEquals(1, shizuku.requests)
            assertEquals(OnboardingStep.Pairing, model.state.value.step)
        }

    @Test
    fun thePairingStepOpensPairingAndAPairedMacCompletesIt() =
        runTest(dispatcher) {
            val (model, probe) = viewModel(sdkInt = OREO)
            repeat(5) { model.onSkip() }
            assertEquals(OnboardingStep.Pairing, model.state.value.step)

            model.effects.test {
                model.onPrimary()
                assertEquals(OnboardingEffect.OpenPairing, awaitItem())
            }
            probe.grants = OnboardingGrants(paired = true)
            model.refresh()

            assertEquals(OnboardingStep.Done, model.state.value.step)
        }

    @Test
    fun finishingRecordsCompletionAndLeavesTheFlow() =
        runTest(dispatcher) {
            val completion = RecordingCompletion()
            val (model, _) = viewModel(completion = completion, sdkInt = OREO)
            repeat(6) { model.onSkip() }
            assertEquals(OnboardingStep.Done, model.state.value.step)

            model.effects.test {
                model.onPrimary()
                assertEquals(OnboardingEffect.Finished, awaitItem())
            }
            assertEquals(1, completion.completions)
        }

    @Test
    fun onboardingIsNotRecordedCompleteUntilTheUserReachesTheEnd() {
        val completion = RecordingCompletion()
        val (model, _) = viewModel(completion = completion, sdkInt = OREO)

        repeat(4) { model.onSkip() }

        assertEquals(0, completion.completions)
    }

    @Test
    fun backReturnsToThePreviousVisibleStep() {
        val (model, _) = viewModel(sdkInt = OREO)
        repeat(3) { model.onSkip() }
        assertEquals(OnboardingStep.NotificationListener, model.state.value.step)

        model.onBack()

        // Not Notifications: the step does not exist on this device, so back skips over it.
        assertEquals(OnboardingStep.WakeWord, model.state.value.step)
    }

    @Test
    fun backOnTheFirstStepStaysPut() {
        val (model, _) = viewModel()

        model.onBack()

        assertEquals(OnboardingStep.Welcome, model.state.value.step)
    }

    @Test
    fun aRefreshOutsideAnAskNeverMarksTheStepDeclined() {
        // Every resume re-probes (a grant can move in system settings while the flow is
        // backgrounded); that must not read as a denial the user never gave.
        val (model, _) = viewModel()
        model.onPrimary()

        model.refresh()

        assertEquals(OnboardingStep.Microphone, model.state.value.step)
        assertFalse(model.state.value.declined)
    }

    @Test
    fun aRefusedShizukuGrantHoldsTheStepInsteadOfWavingTheUserPast() =
        runTest(dispatcher) {
            // The Shizuku answer arrives through the suspending prompt, not an activity result,
            // so this is the one grant whose denial the flow has to notice on its own.
            val (model, _) =
                viewModel(
                    grants = OnboardingGrants(shizuku = ShizukuGrantState.NotGranted),
                    sdkInt = OREO,
                )
            repeat(4) { model.onSkip() }

            model.onPrimary()
            advanceUntilIdle()

            assertEquals(OnboardingStep.Shizuku, model.state.value.step)
            assertTrue(model.state.value.declined)
            assertFalse(model.state.value.asking)
        }

    @Test
    fun steppingBackClearsAPendingAskAndItsDenial() {
        val (model, _) = viewModel()
        model.onPrimary()
        model.onPrimary()
        model.refresh()
        assertTrue(model.state.value.declined)

        model.onBack()

        assertEquals(OnboardingStep.Welcome, model.state.value.step)
        assertFalse(model.state.value.declined)
        assertFalse(model.state.value.asking)
    }

    @Test
    fun theStepReachedSurvivesProcessDeath() {
        // Two steps send the user out of the app (system settings, the Shizuku app), which is
        // exactly when the process is reclaimed; coming back to the welcome would be a reset.
        val saved = SavedStateHandle()
        val (first, _) = viewModel(savedState = saved, sdkInt = OREO)
        repeat(3) { first.onSkip() }
        assertEquals(OnboardingStep.NotificationListener, first.state.value.step)

        val (restored, _) = viewModel(savedState = saved, sdkInt = OREO)

        assertEquals(OnboardingStep.NotificationListener, restored.state.value.step)
    }

    @Test
    fun aRestoredStepThisDeviceDoesNotShowFallsBackToTheStart() {
        // A saved state written on Android 13 and restored after a downgrade, or by an older
        // build, must not strand the flow on a step missing from its own step list.
        val saved = SavedStateHandle()
        val (tiramisu, _) = viewModel(savedState = saved)
        repeat(3) { tiramisu.onSkip() }
        assertEquals(OnboardingStep.Notifications, tiramisu.state.value.step)

        val (restored, _) = viewModel(savedState = saved, sdkInt = OREO)

        assertEquals(OnboardingStep.Welcome, restored.state.value.step)
    }

    private companion object {
        const val OREO = 26
        const val TIRAMISU = 33
    }
}
