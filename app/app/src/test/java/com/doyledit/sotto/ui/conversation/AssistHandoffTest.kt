// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import com.doyledit.sotto.assist.AssistMode
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Unit tests for [shouldEnterVoiceMode], the decision the assist handoff makes once the latch
 * has handed an invocation over (issue #289). It is the one place a gesture turns into an open
 * microphone, so each way of not opening one is pinned.
 */
class AssistHandoffTest {
    @Test
    fun `a voice invocation opens voice mode`() {
        assertTrue(shouldEnterVoiceMode(AssistMode.VOICE, voiceModeActive = false))
    }

    @Test
    fun `a voice invocation arriving during voice mode leaves the live turn alone`() {
        assertFalse(shouldEnterVoiceMode(AssistMode.VOICE, voiceModeActive = true))
    }

    @Test
    fun `a gesture that asked for the keyboard does not open the microphone`() {
        assertFalse(shouldEnterVoiceMode(AssistMode.TEXT, voiceModeActive = false))
    }

    @Test
    fun `nothing claimed opens nothing`() {
        assertFalse(shouldEnterVoiceMode(null, voiceModeActive = false))
    }
}
