// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.onboarding

import android.os.Build
import com.doyledit.sotto.tools.ShizukuGrantState
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The pure parts of the first-run flow: which steps a device shows, and which grant each step
 * is waiting on. Getting a mapping wrong here would either re-prompt for a grant the phone
 * already holds or wave a step through without one, so each is pinned individually.
 */
class OnboardingStateTest {
    @Test
    fun everyStepIsShownOnTiramisuAndLater() {
        assertEquals(OnboardingStep.entries, stepsFor(Build.VERSION_CODES.TIRAMISU))
    }

    @Test
    fun onlyThePostNotificationsStepIsDroppedBelowTiramisu() {
        val steps = stepsFor(Build.VERSION_CODES.O)

        assertEquals(OnboardingStep.entries - OnboardingStep.Notifications, steps)
    }

    @Test
    fun theStepsThatAskForNothingAreAlwaysSatisfied() {
        val nothingHeld = OnboardingGrants()

        assertTrue(OnboardingStep.Welcome.isSatisfiedBy(nothingHeld))
        assertTrue(OnboardingStep.Done.isSatisfiedBy(nothingHeld))
        assertFalse(OnboardingStep.Welcome.primesAGrant)
        assertFalse(OnboardingStep.Done.primesAGrant)
    }

    @Test
    fun eachPrimedStepWaitsOnItsOwnGrant() {
        val cases =
            mapOf(
                OnboardingStep.Microphone to OnboardingGrants(microphone = true),
                OnboardingStep.WakeWord to OnboardingGrants(wakeWordEnabled = true),
                OnboardingStep.Notifications to OnboardingGrants(notifications = true),
                OnboardingStep.NotificationListener to OnboardingGrants(notificationListener = true),
                OnboardingStep.Shizuku to OnboardingGrants(shizuku = ShizukuGrantState.Granted),
                OnboardingStep.RestoreKey to OnboardingGrants(storeKey = true),
                OnboardingStep.Pairing to OnboardingGrants(paired = true),
            )

        for ((step, held) in cases) {
            assertTrue("$step should be satisfied by its own grant", step.isSatisfiedBy(held))
            assertFalse("$step should not be satisfied by nothing", step.isSatisfiedBy(OnboardingGrants()))
            assertTrue("$step primes a grant", step.primesAGrant)
            // No step may be satisfied by another step's grant.
            for ((other, otherHeld) in cases) {
                if (other != step) {
                    assertFalse("$step must not read $other's grant", step.isSatisfiedBy(otherHeld))
                }
            }
        }
    }

    @Test
    fun aRunningButUngrantedShizukuIsNotSatisfied() {
        val running = OnboardingGrants(shizuku = ShizukuGrantState.NotGranted)

        assertFalse(OnboardingStep.Shizuku.isSatisfiedBy(running))
    }
}
