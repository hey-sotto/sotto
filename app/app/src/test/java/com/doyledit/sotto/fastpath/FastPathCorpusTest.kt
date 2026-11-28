// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.fastpath

import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.longOrNull
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.LocalTime

/** Runs every vector of `docs/specs/fast-path.json` through the Kotlin matcher and replies. */
class FastPathCorpusTest {
    private val contract = FastPathFixture.contract
    private val matcher = FastPathFixture.matcher
    private val replies = FastPathFixture.replies

    private fun contactWords(names: List<String>) = matcher.contactWords(names)

    private fun now(text: String?): LocalTime = text?.let(LocalTime::parse) ?: LocalTime.of(9, 0)

    private fun JsonElement.toPlain(): Any? =
        when (this) {
            is JsonNull -> null
            is JsonPrimitive -> if (isString) content else booleanOrNull ?: longOrNull?.toInt() ?: content
            is JsonObject -> mapValues { it.value.toPlain() }
            is JsonArray -> map { it.toPlain() }
        }

    private fun report(failures: List<String>) {
        assertTrue("${failures.size} failures:\n" + failures.take(40).joinToString("\n"), failures.isEmpty())
    }

    @Test
    fun the_contract_has_the_documented_size() {
        assertTrue(contract.positives.size >= 300)
        assertTrue(contract.nearMisses.size >= 690)
        assertTrue(contract.screenVectors.size >= 120)
        assertTrue(contract.replies.replyVectors.size >= 40)
    }

    @Test
    fun every_positive_matches_with_its_intent_tool_and_arguments() {
        val failures = mutableListOf<String>()
        for (entry in contract.positives) {
            val clocks = entry.now?.let { listOf(now(it)) } ?: FastPathFixture.clocks
            for (clock in clocks) checkPositive(entry, clock)?.let(failures::add)
        }
        report(failures)
    }

    private fun checkPositive(
        entry: FastPathContract.Positive,
        clock: LocalTime,
    ): String? {
        val match = matcher.match(entry.text, contactWords(entry.contacts), clock)
        // An alarm with no meridiem depends on the clock, so only a positive that pins `now` fixes its time.
        val clockFree = entry.now == null && match != null && "time" in match.arguments
        val expected = entry.arguments.toPlain()
        return when {
            match == null -> "declined '${entry.text}' at $clock"
            match.intent != entry.intent || match.tool != entry.tool ->
                "'${entry.text}' gave ${match.intent}/${match.tool}"
            clockFree || match.arguments == expected -> null
            else -> "'${entry.text}' args ${match.arguments} != $expected"
        }
    }

    @Test
    fun every_near_miss_declines_at_every_clock() {
        val failures = mutableListOf<String>()
        for (entry in contract.nearMisses) {
            for (clock in FastPathFixture.clocks) {
                val match = matcher.match(entry.text, contactWords(entry.contacts), clock)
                if (match != null) failures += "[${entry.category}] matched '${entry.text}' as ${match.intent}"
            }
        }
        report(failures)
    }

    @Test
    fun every_screen_vector_gives_its_outcome() {
        val failures = mutableListOf<String>()
        for (v in contract.screenVectors) {
            val result = matcher.screen(v.text, contactWords(v.contacts))
            val ok =
                if (v.passes) {
                    result.passes && result.remainder == v.remainder
                } else {
                    !result.passes && result.step == v.step && (v.word == null || result.word == v.word)
                }
            if (!ok) failures += "'${v.text}' expected ${v.passes}/${v.step}/${v.word}/${v.remainder} got $result"
        }
        report(failures)
    }

    @Test
    fun every_duration_vector_renders_and_invalid_lengths_throw() {
        for (v in contract.replies.durationVectors) assertEquals(v.text, replies.duration(v.seconds))
        for (s in contract.replies.durationInvalidSeconds) {
            val thrown = runCatching { replies.duration(s) }.exceptionOrNull()
            assertTrue("$s should throw", thrown is IllegalArgumentException)
        }
    }

    @Test
    fun every_reply_vector_renders_or_declines() {
        val failures = mutableListOf<String>()
        for (v in contract.replies.replyVectors) {
            val got = replies.forToolResult(v.tool, v.arguments, v.output, v.status ?: "ok")
            if (got != v.reply) failures += "${v.tool} ${v.arguments} ${v.output}: expected ${v.reply} got $got"
        }
        report(failures)
    }

    @Test
    fun positive_replies_match_what_the_phone_would_say() {
        val failures =
            contract.positives.filter { it.reply != null }.mapNotNull { entry ->
                val match = matcher.match(entry.text, contactWords(entry.contacts), now(entry.now))
                val got = match?.let(replies::forMatch)
                if (got == entry.reply) null else "'${entry.text}' expected '${entry.reply}' got '$got'"
            }
        report(failures)
    }

    @Test
    fun the_time_reply_and_failure_reply_follow_the_file() {
        assertEquals("It's 6:42 PM.", replies.time(LocalTime.of(18, 42)))
        assertEquals("It's 12:05 AM.", replies.time(LocalTime.of(0, 5)))
        assertEquals("I couldn't set that timer.", replies.failure("timer"))
        for (intent in contract.grammar.intents.filter { it.tool != null }.map { it.intent }) {
            assertTrue(intent, replies.failure(intent).startsWith("I couldn't "))
        }
    }

    @Test
    fun a_veto_word_never_appears_in_a_template() {
        val vetoed = contract.screen.veto.values.flatten().toSet()
        val templateWords = matcher.templateWords()
        val shared = vetoed.intersect(templateWords)
        assertTrue("templates share veto words: $shared", shared.isEmpty())
    }
}
