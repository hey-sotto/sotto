// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.assist

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/**
 * Unit tests for [AssistIntents], the pure mapping from an incoming system intent to the way
 * Sotto should open (issue #289). The assist gesture is the one entry point the user does not
 * reach through the app's own UI, so the mapping has to be exact: an assist action opens the
 * microphone, a keyboard-hinted assist does not, and an ordinary launch is left alone.
 */
class AssistIntentsTest {
    @Test
    fun `the assist gesture opens voice mode`() {
        assertEquals(AssistMode.VOICE, AssistIntents.modeFor(AssistIntents.ACTION_ASSIST))
    }

    @Test
    fun `the other assist actions open voice mode too`() {
        assertEquals(AssistMode.VOICE, AssistIntents.modeFor(AssistIntents.ACTION_VOICE_COMMAND))
        assertEquals(AssistMode.VOICE, AssistIntents.modeFor(AssistIntents.ACTION_VOICE_ASSIST))
    }

    @Test
    fun `an assist asking for the keyboard opens the composer instead of the microphone`() {
        assertEquals(
            AssistMode.TEXT,
            AssistIntents.modeFor(AssistIntents.ACTION_ASSIST, keyboardHint = true),
        )
    }

    @Test
    fun `a keyboard hint on a non-assist launch is still not an invocation`() {
        assertNull(AssistIntents.modeFor(ACTION_MAIN, keyboardHint = true))
    }

    @Test
    fun `an ordinary launcher start is not an assist invocation`() {
        assertNull(AssistIntents.modeFor(ACTION_MAIN))
    }

    @Test
    fun `an intent with no action is not an assist invocation`() {
        assertNull(AssistIntents.modeFor(null))
    }

    private companion object {
        const val ACTION_MAIN = "android.intent.action.MAIN"
    }
}
