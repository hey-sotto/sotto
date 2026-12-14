// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * A popup opened by "Hey sotto" or the assist gesture listens at once, in either input mode.
 * Push-to-talk used to leave the popup idle until the mic button was held.
 */
class VoiceLoopOpeningTest {
    @Test
    fun theOverlayListensAtOnceInPushToTalkToo() {
        assertEquals(VoicePhase.Listening, openingPhase(listenOnOpen = true, handsFree = false))
        assertEquals(VoicePhase.Listening, openingPhase(listenOnOpen = true, handsFree = true))
    }

    @Test
    fun inAppVoiceModeKeepsItsModesRestingState() {
        assertEquals(VoicePhase.Idle, openingPhase(listenOnOpen = false, handsFree = false))
        assertEquals(VoicePhase.Listening, openingPhase(listenOnOpen = false, handsFree = true))
    }

    @Test
    fun pushToTalkOverlayOpensOneHandsFreeListenThatEndsOnSilence() {
        assertTrue(opensAsOneShotListen(listenOnOpen = true, handsFree = false))
        assertFalse(opensAsOneShotListen(listenOnOpen = true, handsFree = true))
        assertFalse(opensAsOneShotListen(listenOnOpen = false, handsFree = false))
    }
}
