// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import org.junit.Assert.assertEquals
import org.junit.Test

/** Which shape the composer pill takes. */
class ComposerLayoutTest {
    @Test
    fun anEmptyUnfocusedDraftIsOneLine() {
        assertEquals(ComposerLayout.Compact, ComposerLayout.of(hasText = false, focused = false, thinkOn = false))
    }

    @Test
    fun typingGivesTheFieldTheFullWidth() {
        assertEquals(ComposerLayout.Expanded, ComposerLayout.of(hasText = true, focused = false, thinkOn = false))
    }

    @Test
    fun focusingAnEmptyFieldRevealsThinkHarderBeforeAnythingIsTyped() {
        assertEquals(ComposerLayout.Expanded, ComposerLayout.of(hasText = false, focused = true, thinkOn = false))
    }

    @Test
    fun aThinkHarderThatIsOnStaysVisibleWhenTheFieldLosesFocus() {
        assertEquals(ComposerLayout.Expanded, ComposerLayout.of(hasText = false, focused = false, thinkOn = true))
    }
}
