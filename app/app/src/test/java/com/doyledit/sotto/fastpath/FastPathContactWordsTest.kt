// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.fastpath

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** The contact rule of `screen.contact` in `docs/specs/fast-path.json`: which name words can veto. */
class FastPathContactWordsTest {
    private val matcher = FastPathFixture.matcher
    private val contract = FastPathFixture.contract

    private fun words(vararg names: String) = matcher.contactWords(names.toList())

    @Test
    fun a_name_of_more_than_two_words_contributes_nothing() {
        assertEquals(emptySet<String>(), words("Happy Time Dental", "The Home Depot", "Five Star Pizza"))
    }

    @Test
    fun a_name_of_one_or_two_words_contributes_its_words() {
        assertEquals(setOf("skip", "jones", "music"), words("Skip Jones", "Music"))
    }

    @Test
    fun ignore_words_are_dropped_from_a_short_name() {
        assertEquals(emptySet<String>(), words("The It"))
        assertEquals(setOf("skip"), words("The Skip"))
    }

    @Test
    fun each_name_is_measured_on_its_own_so_a_short_nickname_still_counts() {
        assertEquals(setOf("skip"), words("Skip The Cat Lady", "Skip"))
    }

    @Test
    fun the_declared_limit_matches_the_contract() {
        assertEquals(2, contract.screen.contact.maxNameWords)
        assertTrue(contract.screen.contact.rule.isNotBlank())
    }

    @Test
    fun every_ignore_word_is_a_template_word_and_none_is_vetoed() {
        val ignore = contract.screen.contact.ignoreWords
        assertEquals("duplicates", ignore.size, ignore.toSet().size)
        val notInTemplates = ignore.toSet() - matcher.templateWords()
        assertTrue("not template words: $notInTemplates", notInTemplates.isEmpty())
        val vetoed = ignore.toSet().intersect(contract.screen.veto.values.flatten().toSet())
        assertTrue("vetoed: $vetoed", vetoed.isEmpty())
    }

    @Test
    fun a_command_word_from_a_short_name_still_vetoes_and_the_rest_of_the_sentence_is_unaffected() {
        assertEquals(
            "contact",
            matcher.screen("what time is it", words("Happy Time")).step,
        )
        assertTrue(matcher.screen("what time is it", words("Happy Time Dental")).passes)
        assertTrue(matcher.screen("will you pause the music", words("Will Baker")).passes)
    }
}
