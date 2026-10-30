// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The rule for when a voice surface may confirm a high-risk tool out loud: only for a turn the
 * owner spoke on that surface, while it is on screen, unmuted, and the phone is unlocked.
 * Anything else goes to the card and its tray alert, which needs an unlock to act on.
 */
class VoiceSurfaceGateTest {
    private fun gate(locked: Boolean = false) =
        VoiceSurfaceGate(isDeviceLocked = { locked }).apply {
            voiceTurnInFlight = true
            visible = true
            muted = false
        }

    @Test
    fun aSpokenTurnOnAVisibleUnlockedSurfaceMayAskOutLoud() {
        assertTrue(gate().allowsSpokenConfirmation())
    }

    @Test
    fun aTypedTurnGoesToTheCard() {
        assertFalse(gate().apply { voiceTurnInFlight = false }.allowsSpokenConfirmation())
    }

    @Test
    fun aBackgroundedSurfaceGoesToTheCard() {
        assertFalse(gate().apply { visible = false }.allowsSpokenConfirmation())
    }

    @Test
    fun aMutedSurfaceGoesToTheCard() {
        assertFalse(gate().apply { muted = true }.allowsSpokenConfirmation())
    }

    @Test
    fun aLockedPhoneGoesToTheCard() {
        assertFalse(gate(locked = true).allowsSpokenConfirmation())
    }
}
