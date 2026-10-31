// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Test

/**
 * Unit tests for [SpokenConfirmation], the pure half of confirming a high-risk tool out loud:
 * the matcher that turns what the owner said into yes, no, or unclear, and the read-back the
 * phone speaks before it listens. An unclear answer is never guessed into a yes, so anything
 * that names both sides, or neither, is UNCLEAR.
 */
class SpokenConfirmationTest {
    @Test
    fun classifyTable() {
        val yes = listOf("yes", "yeah", "yep", "yup", "sure", "ok", "okay", "send", "send it", "do it", "go ahead")
        val no =
            listOf(
                "no", "nope", "not", "cancel", "stop", "don't", "do not", "never mind", "wait", "hold",
                "hold on", "later", "instead", "maybe", "unsure", "don't know",
            )
        for (word in yes) {
            assertEquals(word, SpokenAnswer.YES, SpokenConfirmation.classify(word))
            assertEquals(word, SpokenAnswer.YES, SpokenConfirmation.classify(word.uppercase() + "."))
            val padded = " ${word.replaceFirstChar(Char::uppercase)}! "
            assertEquals(word, SpokenAnswer.YES, SpokenConfirmation.classify(padded))
        }
        for (word in no) {
            assertEquals(word, SpokenAnswer.NO, SpokenConfirmation.classify(word))
            assertEquals(word, SpokenAnswer.NO, SpokenConfirmation.classify(word.uppercase() + "."))
            val padded = " ${word.replaceFirstChar(Char::uppercase)}? "
            assertEquals(word, SpokenAnswer.NO, SpokenConfirmation.classify(padded))
        }
        val table =
            mapOf(
                "Yes, send it." to SpokenAnswer.YES,
                "Yeah, go ahead!" to SpokenAnswer.YES,
                "O.K." to SpokenAnswer.YES,
                // Filler around a yes is still a yes.
                "Um, yes please." to SpokenAnswer.YES,
                "Sotto, just send it." to SpokenAnswer.YES,
                "Okay, send that." to SpokenAnswer.YES,
                "No, cancel that." to SpokenAnswer.NO,
                "Never mind." to SpokenAnswer.NO,
                "Dont" to SpokenAnswer.NO,
                "Don’t." to SpokenAnswer.NO,
                // A negation or hesitation word anywhere is a no, even beside a yes word.
                "yes no" to SpokenAnswer.NO,
                "Don't send it." to SpokenAnswer.NO,
                "Send it to Dad instead" to SpokenAnswer.NO,
                "Call Dad instead" to SpokenAnswer.NO,
                "Not yet, send it later" to SpokenAnswer.NO,
                "Okay, wait" to SpokenAnswer.NO,
                // Anything beyond a plain yes is never a yes.
                "Sure, but change it to see you soon" to SpokenAnswer.UNCLEAR,
                "Text her that I'll be late." to SpokenAnswer.UNCLEAR,
                "Do." to SpokenAnswer.UNCLEAR,
                "Please." to SpokenAnswer.UNCLEAR,
                // "Call" is never a yes: the read-back itself says "Call Mom's mobile?".
                "call" to SpokenAnswer.UNCLEAR,
                "call them" to SpokenAnswer.UNCLEAR,
                // Echoes of the read-back a hot mic could pick up.
                "Call Mom's mobile" to SpokenAnswer.UNCLEAR,
                "Text Mom: I'm on my way home. Send it?" to SpokenAnswer.UNCLEAR,
                "" to SpokenAnswer.UNCLEAR,
                "   " to SpokenAnswer.UNCLEAR,
                // Whole words only: a yes word inside another word is not a yes.
                "Yesterday." to SpokenAnswer.UNCLEAR,
                "Nobody." to SpokenAnswer.UNCLEAR,
                "Calling." to SpokenAnswer.UNCLEAR,
            )
        for ((transcript, expected) in table) {
            assertEquals(transcript, expected, SpokenConfirmation.classify(transcript))
        }
    }

    @Test
    fun theReAskNamesTheToolsOwnAction() {
        // A re-ask only invites words the strict yes set accepts ("call" is not one).
        assertEquals("Sorry, say yes to send it, or cancel?", SpokenConfirmation.reask("send_sms"))
        assertEquals("Sorry, say yes to call, or cancel?", SpokenConfirmation.reask("place_call"))
        assertEquals("Sorry, say yes to go ahead, or cancel?", SpokenConfirmation.reask("toggle_setting"))
    }

    @Test
    fun readBackForSmsNamesContactAndBody() {
        val args = mapOf("to" to "+14155550123", "body" to "I'm on my way home")

        assertEquals(
            "Text Mom's mobile: I'm on my way home. Send it, yes or no?",
            SpokenConfirmation.readBack("send_sms", args, "Mom's mobile"),
        )
        // A body that already ends a sentence keeps its own punctuation.
        assertEquals(
            "Text Mom's mobile: On my way! Send it, yes or no?",
            SpokenConfirmation.readBack("send_sms", args + ("body" to "On my way!"), "Mom's mobile"),
        )
    }

    @Test
    fun readBackForSmsWithNoContactSpellsTheNumber() {
        val args = mapOf("to" to "+14155550123", "body" to "Running late")

        assertEquals(
            "Text 1 4 1 5 5 5 5 0 1 2 3: Running late. Send it, yes or no?",
            SpokenConfirmation.readBack("send_sms", args, null),
        )
    }

    @Test
    fun readBackForACallNamesTheContact() {
        assertEquals(
            "Call Mom's mobile, yes or no?",
            SpokenConfirmation.readBack("place_call", mapOf("to" to "+14155550123"), "Mom's mobile"),
        )
    }

    @Test
    fun readBackForAnotherHighRiskToolUsesTheSummary() {
        assertEquals(
            "Turn on airplane mode. Go ahead, yes or no?",
            SpokenConfirmation.readBack("toggle_setting", emptyMap(), null, summary = "Turn on airplane mode?"),
        )
        assertEquals(
            "Run toggle_setting. Go ahead, yes or no?",
            SpokenConfirmation.readBack("toggle_setting", emptyMap(), null),
        )
    }

    @Test
    fun spokenRecipientDropsTheDigitsWhenALabelIsPresent() {
        assertEquals("Mom's mobile", SpokenConfirmation.spokenRecipient("Mom (mobile) +14155550123"))
        assertEquals("Mom's mobile, number 2", SpokenConfirmation.spokenRecipient("Mom (mobile, #2) +14155550123"))
        assertEquals("Dr Lee", SpokenConfirmation.spokenRecipient("Dr Lee +14155550123"))
        assertEquals("1 4 1 5 5 5 5 0 1 2 3", SpokenConfirmation.spokenRecipient("+14155550123"))
        assertNull(SpokenConfirmation.spokenRecipient(null))
        assertNull(SpokenConfirmation.spokenRecipient("  "))
    }

    @Test
    fun noTailOfAnyReadBackOrReAskIsAYes() {
        // Over Bluetooth the tail of the question can reach a mic that opens a beat too early, and
        // a capture may hold only its last half second, so no suffix of the question, from its
        // last word to the whole text, may classify as a yes.
        val spoken =
            listOf(
                SpokenConfirmation.readBack("send_sms", mapOf("to" to "+14155550123", "body" to "ok"), "Mom's mobile"),
                SpokenConfirmation.readBack("send_sms", mapOf("to" to "+14155550123", "body" to "Yes!"), null),
                SpokenConfirmation.readBack("send_sms", mapOf("to" to "+14155550123"), "Mom's mobile"),
                SpokenConfirmation.readBack("place_call", mapOf("to" to "+14155550123"), "Mom's mobile"),
                SpokenConfirmation.readBack("toggle_setting", emptyMap(), null, summary = "Send it"),
                SpokenConfirmation.readBack("toggle_setting", emptyMap(), null),
                SpokenConfirmation.reask("send_sms"),
                SpokenConfirmation.reask("place_call"),
                SpokenConfirmation.reask("toggle_setting"),
            )
        for (question in spoken) {
            val words = question.trim().split(Regex("\\s+"))
            for (count in 1..words.size) {
                val tail = words.takeLast(count).joinToString(" ")
                assertNotEquals("\"$tail\" from \"$question\"", SpokenAnswer.YES, SpokenConfirmation.classify(tail))
            }
        }
    }
}
