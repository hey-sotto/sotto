// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The rule for when a voice surface may confirm a high-risk tool out loud: only for a request
 * whose turn id this surface minted for its own spoken send and whose turn is still running,
 * while the surface is on screen, unmuted, and the phone is unlocked. Anything else goes to the
 * card and its tray alert, which needs an unlock to act on. Also the turn tracker the voice loop
 * uses to mint, record, and drop those ids.
 */
class VoiceSurfaceGateTest {
    private fun gate(locked: Boolean = false) =
        VoiceSurfaceGate(isDeviceLocked = { locked }).apply {
            visible = true
            muted = false
            record(SPOKEN_TURN)
        }

    @Test
    fun aRequestWhoseTurnThisSurfaceRecordedIsSpoken() {
        assertTrue(gate().allowsSpokenConfirmation(SPOKEN_TURN))
    }

    @Test
    fun afterTheTurnEndsTheSameIdGoesToTheCard() {
        val subject = gate()

        subject.forget(SPOKEN_TURN)

        assertFalse(subject.allowsSpokenConfirmation(SPOKEN_TURN))
    }

    @Test
    fun aRequestFromATurnThisSurfaceDidNotSendGoesToTheCard() {
        // A typed turn in the activity can run while the overlay's own spoken turn is in flight;
        // its request must not be spoken in the overlay.
        assertFalse(gate().allowsSpokenConfirmation("turn_typed_elsewhere"))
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
    fun aVoiceTurnIdIsALowercaseUuidTheMacAccepts() {
        val id = newVoiceTurnId()

        assertTrue(id, Regex("^[0-9A-Za-z-]{8,64}$").matches(id))
        assertTrue(id, Regex("^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$").matches(id))
        assertNotEquals(id, newVoiceTurnId())
    }

    @Test
    fun theTrackerRecordsEachVoiceTurnAndDropsItWhenItEnds() {
        val subject = gate()
        val ids = ArrayDeque(listOf("turn-one-0001", "turn-two-0002"))
        val tracker = VoiceTurnTracker(subject, mint = { ids.removeFirst() })

        val first = tracker.begin()
        assertEquals("turn-one-0001", first)
        assertTrue(subject.allowsSpokenConfirmation(first))

        // A new voice turn (the previous one was barged in on) drops the previous id.
        val second = tracker.begin()
        assertFalse(subject.allowsSpokenConfirmation(first))
        assertTrue(subject.allowsSpokenConfirmation(second))

        tracker.end()
        assertFalse(subject.allowsSpokenConfirmation(second))
        // Ending twice is harmless.
        tracker.end()
    }

    private companion object {
        const val SPOKEN_TURN = "turn_spoken_here"
    }
}
