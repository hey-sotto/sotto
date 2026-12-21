// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import org.junit.Assert.assertEquals
import org.junit.Test

class ComposerDictationTest {
    @Test
    fun theDictatedTextReplacesTheBoxWhenTheOwnerHasNotEditedItSinceStop() {
        assertEquals("Text Tom, hi.", ComposerDictation.resolve("draft", "draft", "Text Tom, hi."))
    }

    @Test
    fun anEditMadeWhileTheMacWasAnsweringIsKept() {
        assertEquals("draft plus mine", ComposerDictation.resolve("draft plus mine", "draft", "Text Tom, hi."))
    }

    @Test
    fun aCaptureNobodyStoppedByHandReplacesTheBoxAsBefore() {
        assertEquals("Text Tom, hi.", ComposerDictation.resolve("draft", null, "Text Tom, hi."))
    }
}
