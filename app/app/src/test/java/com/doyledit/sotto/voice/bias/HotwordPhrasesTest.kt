// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.bias

import com.doyledit.sotto.tools.ContactEntry
import com.doyledit.sotto.tools.ContactNumber
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The hotword list (issue #450): command phrases always, names only anchored to a command, full
 * names only for contacts saved as more than one word, uppercase ASCII, and no one-word phrase
 * that is a prefix of another included name.
 */
class HotwordPhrasesTest {
    private fun contact(
        name: String,
        vararg nicknames: String,
    ) = ContactEntry(name, nicknames.toList(), listOf(ContactNumber("4155550100", "mobile")))

    @Test
    fun commandPhrasesAlwaysLead() {
        assertEquals(listOf("SET A TIMER", "SET AN ALARM", "REMIND ME"), HotwordPhrases.build(emptyList()))
    }

    @Test
    fun aFullNameIsAnchoredToEveryCommandAndNeverReducedToItsFirstName() {
        val phrases = HotwordPhrases.build(listOf(contact("Jane Doe")))

        assertEquals(
            HotwordPhrases.COMMAND_PHRASES + listOf("TEXT JANE DOE", "CALL JANE DOE", "SEND A MESSAGE TO JANE DOE"),
            phrases,
        )
        assertFalse("a first-name phrase switches the full name off", phrases.any { it.endsWith(" JANE") })
    }

    @Test
    fun oneWordContactsAndNicknamesGetOneWordPhrases() {
        val phrases = HotwordPhrases.build(listOf(contact("Mom"), contact("Robert Boyle", "Bob")))

        assertTrue("TEXT MOM" in phrases)
        assertTrue("CALL BOB" in phrases)
        assertTrue("SEND A MESSAGE TO ROBERT BOYLE" in phrases)
        assertFalse("CALL ROBERT" in phrases)
    }

    @Test
    fun everyPhraseIsUppercaseWithAccentsFolded() {
        val phrases = HotwordPhrases.build(listOf(contact("José García"), contact("Zoë Martin"), contact("Renée")))

        assertTrue("TEXT JOSE GARCIA" in phrases)
        assertTrue("CALL ZOE MARTIN" in phrases)
        assertTrue("TEXT RENEE" in phrases)
        assertTrue("sherpa silently ignores any lowercase phrase", phrases.all { it == it.uppercase() })
        assertTrue(phrases.all { phrase -> phrase.all { it in 'A'..'Z' || it == ' ' || it == '\'' } })
    }

    @Test
    fun aOneWordNameThatPrefixesAnotherNameIsDropped() {
        val phrases = HotwordPhrases.build(listOf(contact("Mo"), contact("Mom"), contact("Mo Khan")))

        assertFalse("TEXT MO would switch TEXT MOM off", "TEXT MO" in phrases)
        assertTrue("TEXT MOM" in phrases)
        assertTrue("TEXT MO KHAN" in phrases)
    }

    @Test
    fun aNicknameThatPrefixesItsOwnFullNameIsDropped() {
        val phrases = HotwordPhrases.build(listOf(contact("Jane Doe", "Jane")))

        assertFalse("TEXT JANE" in phrases)
        assertTrue("TEXT JANE DOE" in phrases)
    }

    @Test
    fun theSeparatorJoinsPhrases() {
        assertEquals("SET A TIMER/TEXT MOM", HotwordPhrases.encode(listOf("SET A TIMER", "TEXT MOM")))
    }

    @Test
    fun normalizeKeepsOnlyWhatTheVocabularyCanSpell() {
        assertEquals("JOSE GARCIA", HotwordPhrases.normalize("José García"))
        assertEquals("MARY ANN SMITH", HotwordPhrases.normalize("Mary-Ann  Smith"))
        assertEquals("O'BRIEN", HotwordPhrases.normalize("O’Brien"))
        assertEquals("DAD", HotwordPhrases.normalize("Dad ❤️"))
        assertEquals("AC DC", HotwordPhrases.normalize("AC/DC"))
        assertEquals("STRASSE", HotwordPhrases.normalize("Straße"))
        assertNull("a digit is said as a word", HotwordPhrases.normalize("7-Eleven"))
        assertNull("a letter with no ASCII fold is not half-spelled", HotwordPhrases.normalize("Bjørn"))
        assertNull(HotwordPhrases.normalize("❤️"))
    }

    @Test
    fun aNameTheVocabularyCannotSpellIsLeftOut() {
        val phrases = HotwordPhrases.build(listOf(contact("李雷"), contact("Bjørn Ek")))

        assertEquals(HotwordPhrases.COMMAND_PHRASES, phrases)
    }
}
