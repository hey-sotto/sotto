// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.macstt

import com.doyledit.sotto.fastpath.FastPathFixture
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class MacTextNormalizerTest {
    private fun norm(text: String) = MacTextNormalizer.normalize(text)

    @Test
    fun upperCasesAndStripsPunctuation() {
        assertEquals("WHAT TIME IS IT IN TOKYO", norm("What time is it in Tokyo?"))
    }

    @Test
    fun keepsApostrophesInsideWords() {
        assertEquals("DON'T STOP THE MUSIC", norm("Don't stop the music."))
    }

    @Test
    fun spellsOutDigits() {
        assertEquals("SET A TIMER FOR TEN MINUTES", norm("Set a timer for 10 minutes."))
        assertEquals("TWENTY ONE", norm("21"))
        assertEquals("ONE HUNDRED AND FIVE", norm("105"))
        assertEquals("ONE THOUSAND TWO HUNDRED", norm("1,200"))
    }

    @Test
    fun spellsOutClockTimes() {
        assertEquals("SET AN ALARM FOR SEVEN THIRTY A M", norm("Set an alarm for 7:30 a.m."))
        assertEquals("SIX OH FIVE P M", norm("6:05 PM"))
        assertEquals("SEVEN O'CLOCK", norm("7:00 o'clock"))
    }

    @Test
    fun spellsOutCurrency() {
        assertEquals("FIVE DOLLARS", norm("\$5"))
        assertEquals("TWELVE DOLLARS AND FIFTY CENTS", norm("\$12.50"))
        assertEquals("TEN EUROS", norm("€10"))
        assertEquals("THREE POUNDS", norm("£3"))
    }

    @Test
    fun amountsPastLongRangeSpellDigitByDigitInsteadOfThrowing() {
        val ten = "ONE TWO THREE FOUR FIVE SIX SEVEN EIGHT NINE ZERO"
        assertEquals("$ten $ten DOLLARS", norm("\$12345678901234567890"))
        assertEquals("$ten $ten ONE TWO THREE FOUR FIVE", norm("1234567890123456789012345"))
    }

    @Test
    fun foldsAccents() {
        assertEquals("CALL JOSE AT THE CAFE", norm("Call José at the café"))
    }

    @Test
    fun spellsOutAbbreviationsWithPeriods() {
        assertEquals("TEXT DOCTOR SMITH", norm("Text Dr. Smith"))
        assertEquals("CALL MISTER JONES", norm("Call Mr. Jones"))
    }

    @Test
    fun spellsOutOrdinalsAndPercent() {
        assertEquals("THE THIRD OF MAY", norm("The 3rd of May"))
        assertEquals("FIFTY PERCENT", norm("50%"))
    }

    @Test
    fun readsLeadingZerosAndBareDecimalsAsSpoken() {
        assertEquals("SEVEN OH FIVE", norm("7 05"))
        assertEquals("ZERO NINE NINE", norm("099"))
        assertEquals("POINT FIVE", norm(".5"))
        assertEquals("ONE POINT FIVE", norm("1.5"))
    }

    @Test
    fun emptyOrSymbolOnlyTextYieldsNull() {
        assertNull(MacTextNormalizer.normalizeOrNull("   "))
        assertNull(MacTextNormalizer.normalizeOrNull("?!."))
    }

    @Test
    fun recordedParakeetOutputsNormalizeToTheZipformerForm() {
        val cases =
            mapOf(
                "Text Mom, I'll be there at 5:15." to "TEXT MOM I'LL BE THERE AT FIVE FIFTEEN",
                "Remind me to call Dr. Patel at 3 p.m." to "REMIND ME TO CALL DOCTOR PATEL AT THREE P M",
                "Set a timer for 1 hour and 30 minutes." to "SET A TIMER FOR ONE HOUR AND THIRTY MINUTES",
                "Send a message to Zoë: I owe you \$20." to "SEND A MESSAGE TO ZOE I OWE YOU TWENTY DOLLARS",
            )
        cases.forEach { (heard, expected) -> assertEquals(heard, expected, norm(heard)) }
    }

    @Test
    fun everyFastPathPositiveStillMatchesTheSameRequestAfterNormalizing() {
        val matcher = FastPathFixture.matcher
        val failures = mutableListOf<String>()
        for (entry in FastPathFixture.contract.positives) {
            val words = matcher.contactWords(entry.contacts)
            for (clock in FastPathFixture.clocks) {
                val before = matcher.match(entry.text, words, clock)
                val after = matcher.match(norm(entry.text), words, clock)
                if (before != after) failures += "'${entry.text}' -> '${norm(entry.text)}' at $clock: $after"
            }
        }
        assertTrue("${failures.size} changed:\n" + failures.take(30).joinToString("\n"), failures.isEmpty())
    }

    @Test
    fun normalizingNeverAddsAMatchTheSameWordsWithoutPunctuationWouldNotHave() {
        // The zipformer never writes punctuation, so an entry that declines only because of a stray
        // comma or colon says nothing about its normalized form. Everything else must still decline.
        val matcher = FastPathFixture.matcher
        val heldOut = FastPathFixture.heldOutTexts()
        assertTrue(heldOut.size >= 100)
        val failures = mutableListOf<String>()
        val entries =
            FastPathFixture.contract.nearMisses.map { it.text to it.contacts } +
                heldOut.map { it to emptyList() }
        for ((text, contacts) in entries) {
            val words = matcher.contactWords(contacts)
            val plain = text.lowercase().replace(Regex("[^a-z' ]"), " ").trim().replace(Regex("\\s+"), " ")
            for (clock in FastPathFixture.clocks) {
                val plainMatches = matcher.match(plain, words, clock) != null
                if (!plainMatches && matcher.match(norm(text), words, clock) != null) {
                    failures += "'$text' matched after normalizing"
                }
            }
        }
        assertTrue("${failures.size} false matches:\n" + failures.take(30).joinToString("\n"), failures.isEmpty())
    }
}
