// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** A restored voice mode passes the microphone gate a fresh entry does (issue #441). */
class RestoredVoiceModeTest {
    @Test
    fun aRestoredVoiceModeSurvivesOnlyWithTheMicrophoneGranted() {
        assertTrue(restoredVoiceMode(restored = true, micGranted = true))
        assertFalse(
            "a revoked grant must not reopen voice mode",
            restoredVoiceMode(restored = true, micGranted = false),
        )
    }

    @Test
    fun aVoiceModeThatWasNotOpenStaysClosed() {
        assertFalse(restoredVoiceMode(restored = false, micGranted = true))
    }
}
