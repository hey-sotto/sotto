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
            recordVoiceTurn(SPOKEN_TURN)
        }

    @Test
    fun aSpokenTurnOnAVisibleUnlockedSurfaceMayAskOutLoud() {
        assertTrue(gate().allowsSpokenConfirmation(SPOKEN_TURN))
    }

    @Test
    fun aTypedTurnGoesToTheCard() {
        assertFalse(gate().apply { voiceTurnInFlight = false }.allowsSpokenConfirmation(SPOKEN_TURN))
    }

    @Test
    fun aBackgroundedSurfaceGoesToTheCard() {
        assertFalse(gate().apply { visible = false }.allowsSpokenConfirmation(SPOKEN_TURN))
    }

    @Test
    fun aMutedSurfaceGoesToTheCard() {
        assertFalse(gate().apply { muted = true }.allowsSpokenConfirmation(SPOKEN_TURN))
    }

    @Test
    fun aLockedPhoneGoesToTheCard() {
        assertFalse(gate(locked = true).allowsSpokenConfirmation(SPOKEN_TURN))
    }

    @Test
    fun aRequestFromATurnThisSurfaceDidNotSendGoesToTheCard() {
        // A typed turn in the activity can run while the overlay's own spoken turn is in flight;
        // its request must not be spoken in the overlay.
        val subject = gate()

        assertFalse(subject.allowsSpokenConfirmation("turn_typed_elsewhere"))
        assertTrue(subject.allowsSpokenConfirmation(SPOKEN_TURN))
    }

    @Test
    fun aSurfaceThatCannotProveAnyTurnUsesTheCard() {
        // Today the phone cannot learn the Mac's turn id for its own send, so nothing is recorded
        // and every request goes to the card.
        val subject =
            VoiceSurfaceGate(isDeviceLocked = { false }).apply {
                voiceTurnInFlight = true
                visible = true
            }

        assertFalse(subject.allowsSpokenConfirmation(SPOKEN_TURN))
    }

    private companion object {
        const val SPOKEN_TURN = "turn_spoken_here"
    }
}
