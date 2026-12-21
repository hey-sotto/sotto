// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.macstt

import com.doyledit.sotto.tools.ContactEntry
import com.doyledit.sotto.tools.ContactNumber
import com.doyledit.sotto.voice.bias.SpeechBias
import com.doyledit.sotto.voice.bias.TranscriptNameCorrector
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class MacTextMergeTest {
    private fun contact(name: String) = ContactEntry(name, emptyList(), listOf(ContactNumber("4155550100", "mobile")))

    private val book =
        listOf(
            contact("Mom"),
            contact("Zoë Martin"),
            contact("John Smith"),
            contact("John Miller"),
            contact("Jon Baker"),
            contact("Ben Kane"),
            contact("Ben Ortiz"),
        )
    private val bias = SpeechBias(emptyList(), TranscriptNameCorrector(book))
    private val phoneRaw = "TEXT TOM HOW ARE YOU"
    private val phoneFinal = "Text Tom how are you?"

    private fun merge(
        mac: String?,
        raw: String? = phoneRaw,
        final: String? = phoneFinal,
    ) = MacTextMerge.merge(mac, raw, final, bias::correct)

    @Test
    fun theMacTextWinsAndKeepsItsOwnPunctuationAndCasing() {
        val merged = merge("Text Tom, how are you?")
        assertTrue(merged.usedMac)
        assertEquals("TEXT TOM HOW ARE YOU", merged.rawFull)
        assertEquals("Text Tom, how are you?", merged.finalText)
    }

    @Test
    fun digitsAndAbbreviationsReachTheRawFormInTheZipformersWords() {
        val merged = merge("Set a timer for 5 minutes, Dr. Smith.")
        assertEquals("SET A TIMER FOR FIVE MINUTES DOCTOR SMITH", merged.rawFull)
        assertEquals("Set a timer for 5 minutes, Dr. Smith.", merged.finalText)
    }

    @Test
    fun aMisheardNameIsCorrectedInBothTheRawAndTheFinalText() {
        val merged = merge("Text Zoey, I'm late.")
        assertEquals("TEXT ZOE I'M LATE", merged.rawFull)
        assertEquals("Text Zoe, I'm late.", merged.finalText)
    }

    @Test
    fun aFusedCommandIsSplitInTheFinalTextToo() {
        val small = TranscriptNameCorrector(listOf(contact("Mom"), contact("Robert Boyle")))
        val merged = MacTextMerge.merge("Textman that I'm late.", phoneRaw, phoneFinal, small::correct)
        assertEquals("TEXT MOM THAT I'M LATE", merged.rawFull)
        assertEquals("Text Mom that I'm late.", merged.finalText)
    }

    @Test
    fun aSharedFirstNameIsLeftForTheResolver() {
        val merged = merge("Text Ben, can you grab milk?")
        assertEquals("TEXT BEN CAN YOU GRAB MILK", merged.rawFull)
        assertEquals("Text Ben, can you grab milk?", merged.finalText)
    }

    @Test
    fun twoJohnsAndAJonNeverCollapseIntoOne() {
        assertEquals("CALL JAHN", merge("Call Jahn.").rawFull)
        assertEquals("Call Jahn.", merge("Call Jahn.").finalText)
    }

    @Test
    fun aSurnameIsNeverAdded() {
        val merged = merge("Text Zoey Marten, hi.")
        assertEquals("TEXT ZOE MARTEN HI", merged.rawFull)
        assertEquals("Text Zoe Marten, hi.", merged.finalText)
    }

    @Test
    fun noMacTextKeepsThePhonesText() {
        for (mac in listOf(null, "", "   ")) {
            val merged = merge(mac)
            assertFalse(merged.usedMac)
            assertEquals(phoneRaw, merged.rawFull)
            assertEquals(phoneFinal, merged.finalText)
        }
    }

    @Test
    fun textThatNormalizesToNothingFallsBackToThePhone() {
        val merged = merge("... ?!")
        assertFalse(merged.usedMac)
        assertEquals(phoneFinal, merged.finalText)
    }

    @Test
    fun macTextOnlyIsUsedWhenThePhoneRecognizerFailed() {
        val merged = merge("Text Tom, hi.", raw = null, final = null)
        assertTrue(merged.usedMac)
        assertEquals("TEXT TOM HI", merged.rawFull)
        assertEquals("Text Tom, hi.", merged.finalText)
    }

    @Test
    fun aFailingCorrectorCostsTheCorrectionNotTheTranscript() {
        val merged = MacTextMerge.merge("Text Tom, hi.", phoneRaw, phoneFinal) { error("boom") }
        assertTrue(merged.usedMac)
        assertEquals("TEXT TOM HI", merged.rawFull)
    }
}
