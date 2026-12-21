// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.settings

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class MacTranscriptionWordsTest {
    private val all =
        listOf(
            MacTranscriptionWords.SECTION,
            MacTranscriptionWords.LABEL,
            MacTranscriptionWords.SUPPORT,
            MacTranscriptionWords.NOTICE_TITLE,
            MacTranscriptionWords.NOTICE_BODY,
            MacTranscriptionWords.GOT_IT,
            MacTranscriptionWords.GOT_IT_DESCRIPTION,
        )

    @Test
    fun theToggleLabelIsExact() {
        assertEquals("Use my Mac for speech recognition when connected", MacTranscriptionWords.LABEL)
    }

    @Test
    fun theSpokenToggleCarriesTheLabelTheStateAndTheSupportingLine() {
        val on = MacTranscriptionWords.toggleDescription(true)
        val off = MacTranscriptionWords.toggleDescription(false)
        assertTrue(on.startsWith("${MacTranscriptionWords.LABEL}, on."))
        assertTrue(off.startsWith("${MacTranscriptionWords.LABEL}, off."))
        assertTrue(on.endsWith(MacTranscriptionWords.SUPPORT))
        assertTrue(off.endsWith(MacTranscriptionWords.SUPPORT))
    }

    @Test
    fun theNoticeSaysWhereTheAudioGoesWhenAndThatItIsNeverStoredAndCanBeTurnedOff() {
        val body = MacTranscriptionWords.NOTICE_BODY
        assertTrue("your voice goes to it" in body)
        assertTrue("If your paired Mac runs the speech recognizer" in body)
        assertTrue("never stored" in body)
        assertTrue("turn this off" in body)
    }

    @Test
    fun noCopyHasAnEmDash() {
        assertFalse(all.any { '\u2014' in it })
    }
}
