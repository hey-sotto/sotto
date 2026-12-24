// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.diagnostics

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** A fast-path event reads as plain words in the log screen and as one line in the export. */
class DiagnosticsFastPathTextTest {
    private val declined =
        FastPathEvent(0L, FastPathIntent.TIMER, FastPathOutcome.DECLINED, FastPathStep.PROJECT, durationMillis = 3L)
    private val handled =
        FastPathEvent(0L, FastPathIntent.PAUSE, FastPathOutcome.HANDLED, step = null, durationMillis = 41L)

    @Test
    fun the_export_line_names_the_intent_and_the_declined_step_only() {
        val text = DiagnosticsText.render(listOf(declined))

        assertEquals("1970-01-01T00:00:00Z fastpath intent=TIMER outcome=DECLINED step=PROJECT durationMs=3\n", text)
    }

    @Test
    fun the_screen_text_says_what_happened_without_a_transcript() {
        val said = DiagnosticsWords.describe(handled, spoken = false)

        assertTrue(said, said.contains("pause", ignoreCase = true))
        assertFalse(said, DiagnosticsWords.describe(declined, spoken = true).isBlank())
    }

    @Test
    fun a_contact_decline_reads_as_a_contact_name_without_naming_one() {
        val event =
            FastPathEvent(0L, FastPathIntent.PAUSE, FastPathOutcome.DECLINED, FastPathStep.CONTACT, durationMillis = 2L)

        assertEquals(
            "Quick command pause went to your Mac (a contact name matched).",
            DiagnosticsWords.describe(event, spoken = false),
        )
        assertEquals(
            "1970-01-01T00:00:00Z fastpath intent=PAUSE outcome=DECLINED step=CONTACT durationMs=2\n",
            DiagnosticsText.render(listOf(event)),
        )
    }
}
