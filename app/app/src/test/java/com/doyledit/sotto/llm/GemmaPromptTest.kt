// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.llm

import com.doyledit.sotto.chat.ChatMessage
import com.doyledit.sotto.chat.Role
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The on-device prompt is assembled on the phone, not by the orchestrator, so the Gemma
 * turn template and the context budget are this app's responsibility. These pin both.
 */
class GemmaPromptTest {
    @Test
    fun bothPersonasNameTheProductInLowercase() {
        for (preamble in listOf(GemmaPrompt.TEXT_PREAMBLE, GemmaPrompt.VOICE_PREAMBLE)) {
            assertTrue(preamble.startsWith("You are sotto, "))
            assertFalse(preamble.contains("Sotto"))
        }
    }

    @Test
    fun foldsThePreambleIntoTheFirstUserTurnAndLeavesTheModelTurnOpen() {
        val rendered = GemmaPrompt.render(listOf(ChatMessage(Role.User, "What time is it?")))

        assertTrue(rendered.startsWith("<start_of_turn>user\n"))
        assertTrue(rendered.contains(GemmaPrompt.TEXT_PREAMBLE))
        assertTrue(rendered.contains("What time is it?"))
        assertTrue("the model turn is left open for generation", rendered.endsWith("<start_of_turn>model\n"))
        val userTurns = rendered.occurrences("<start_of_turn>user")
        assertEquals("the preamble rides the first user turn, not its own", 1, userTurns)
    }

    @Test
    fun mapsTheAssistantRoleOntoGemmasModelTurn() {
        val rendered =
            GemmaPrompt.render(
                listOf(
                    ChatMessage(Role.User, "Hi"),
                    ChatMessage(Role.Assistant, "Hello"),
                    ChatMessage(Role.User, "Again"),
                ),
            )

        assertTrue(rendered.contains("<start_of_turn>model\nHello<end_of_turn>\n"))
        assertTrue(rendered.indexOf("Hi") < rendered.indexOf("Hello"))
        assertTrue(rendered.indexOf("Hello") < rendered.indexOf("Again"))
        assertEquals(2, rendered.occurrences("<start_of_turn>user"))
    }

    @Test
    fun usesTheSpokenPersonaInVoiceMode() {
        val spoken = GemmaPrompt.render(listOf(ChatMessage(Role.User, "Hi")), voice = true)

        assertTrue(spoken.contains(GemmaPrompt.VOICE_PREAMBLE))
        assertFalse(spoken.contains(GemmaPrompt.TEXT_PREAMBLE))
        assertTrue("the spoken persona forbids Markdown", GemmaPrompt.VOICE_PREAMBLE.contains("Markdown"))
    }

    @Test
    fun dropsTheOldestTurnsToFitTheContextBudget() {
        val history =
            listOf(
                ChatMessage(Role.User, "OLDEST"),
                ChatMessage(Role.Assistant, "x".repeat(400)),
                ChatMessage(Role.User, "NEWEST"),
            )

        val rendered = GemmaPrompt.render(history, maxChars = 300)

        assertFalse("the oldest turn is dropped first", rendered.contains("OLDEST"))
        assertTrue("the newest user turn always survives", rendered.contains("NEWEST"))
        assertTrue(rendered.endsWith("<start_of_turn>model\n"))
    }

    @Test
    fun keepsTheNewestUserTurnEvenWhenItAloneExceedsTheBudget() {
        val huge = "q".repeat(500)

        val rendered = GemmaPrompt.render(listOf(ChatMessage(Role.User, huge)), maxChars = 50)

        assertTrue("truncating the question would answer a different one", rendered.contains(huge))
    }

    @Test
    fun trimmingAlwaysLeavesAUserTurnFirst() {
        // Gemma's instruction template assumes the conversation opens on a user turn, so a
        // window that starts on a model turn is out-of-distribution input.
        val history =
            listOf(
                ChatMessage(Role.User, "q".repeat(500)),
                ChatMessage(Role.Assistant, "Sure."),
                ChatMessage(Role.User, "And now?"),
            )

        val rendered = GemmaPrompt.render(history, maxChars = 400)

        assertTrue(rendered.startsWith("<start_of_turn>user\n"))
        assertFalse("the orphaned model turn goes with its question", rendered.contains("Sure."))
        assertTrue(rendered.contains("And now?"))
    }

    @Test
    fun stripsTurnMarkersTheRuntimeMayLeakIntoTheReply() {
        assertEquals("Sure", GemmaPrompt.stripTurnMarkers("Sure<end_of_turn>"))
        assertEquals("Sure", GemmaPrompt.stripTurnMarkers("Sure<eos>"))
        assertEquals("Sure", GemmaPrompt.stripTurnMarkers("Sure<start_of_turn>"))
        assertEquals("ordinary text is untouched", "ordinary text", GemmaPrompt.stripTurnMarkers("ordinary text"))
    }

    private fun String.occurrences(needle: String): Int = split(needle).size - 1
}
