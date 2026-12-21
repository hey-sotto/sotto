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
        val merged = MacTextMerge.merge("Text Tom, hi.", phoneRaw, phoneFinal, { error("boom") })
        assertTrue(merged.usedMac)
        assertEquals("TEXT TOM HI", merged.rawFull)
    }

    private val spliceBook =
        listOf(
            contact("Mom"),
            contact("Aaliyah Nakamura"),
            contact("Dr Okafor"),
            contact("Chidi Okonkwo"),
            contact("Ben Kane"),
            contact("Ben Ortiz"),
            contact("John Smith"),
        )
    private val spliceBias = SpeechBias(emptyList(), TranscriptNameCorrector(spliceBook))

    private fun splice(
        mac: String?,
        raw: String?,
        final: String? = null,
    ) = MacTextMerge.merge(mac, raw, final, spliceBias::correct, spliceBias::nameSlot)

    @Test
    fun aSavedFirstWordFromThePhoneReplacesTheMacsGarbledName() {
        val merged = splice("Text Quill Anko, I'm late.", "TEXT CHIDI I'M LATE")
        assertTrue(merged.usedMac)
        assertEquals("TEXT CHIDI I'M LATE", merged.rawFull)
        assertEquals("Text Chidi, I'm late.", merged.finalText)
    }

    @Test
    fun aFullSavedNameFromThePhoneReplacesTheMacWordsBeforeTheMatchingTail() {
        val merged = splice("Text K. Leonakimiori, I'm late.", "TEXT AALIYAH NAKAMURA I'M LATE")
        assertEquals("TEXT AALIYAH NAKAMURA I'M LATE", merged.rawFull)
        assertEquals("Text Aaliyah Nakamura, I'm late.", merged.finalText)
    }

    @Test
    fun aTitleLedNameKeepsTheMacsTitleAndTakesThePhonesSurname() {
        val merged = splice("Call Dr. Arcafer.", "CALL DOCTOR OKAFOR")
        assertEquals("CALL DOCTOR OKAFOR", merged.rawFull)
        assertEquals("Call Dr. Okafor.", merged.finalText)
    }

    @Test
    fun noSpliceWhenTheMacNameAlreadyResolves() {
        val merged = splice("Text Mom, I'm late.", "TEXT AALIYAH NAKAMURA I AM LATE")
        assertEquals("Text Mom, I'm late.", merged.finalText)
        assertEquals("TEXT MOM I'M LATE", merged.rawFull)
    }

    @Test
    fun noSpliceWhenNeitherNameResolves() {
        val merged = splice("Text Quill Anko, I'm late.", "TEXT QUIL ANCO I AM LATE")
        assertEquals("Text Quill Anko, I'm late.", merged.finalText)
    }

    @Test
    fun noSpliceWhenThePhoneNameDoesNotResolveButTheMacDoes() {
        val merged = splice("Text Aaliyah Nakamura, hi.", "TEXT K LEONAKIMIORI HI")
        assertEquals("Text Aaliyah Nakamura, hi.", merged.finalText)
    }

    @Test
    fun noSpliceWithoutACommandInEitherText() {
        assertEquals("Tell Quill Anko hi.", splice("Tell Quill Anko hi.", "TELL CHIDI HI").finalText)
        assertEquals("Text Quill Anko, hi.", splice("Text Quill Anko, hi.", "TELL CHIDI HI").finalText)
        assertEquals("Tell Quill Anko hi.", splice("Tell Quill Anko hi.", "TEXT CHIDI HI").finalText)
    }

    @Test
    fun noSpliceWhenThePhoneTextIsMissing() {
        assertEquals("Text Quill Anko, hi.", splice("Text Quill Anko, hi.", null).finalText)
    }

    @Test
    fun aSharedFirstNameIsNeverCollapsedBySplicing() {
        val merged = splice("Text Ben, can you grab milk?", "TEXT BEN CAN YOU GRAB MILK")
        assertEquals("Text Ben, can you grab milk?", merged.finalText)
        assertEquals("TEXT BEN CAN YOU GRAB MILK", merged.rawFull)
    }

    @Test
    fun aSurnameMisheardAfterARealFirstNameStaysAsHeard() {
        assertEquals("Call John Smyth.", splice("Call John Smyth.", "CALL JOHN SMITH").finalText)
    }

    @Test
    fun aFusedCommandIsCorrectedNotSpliced() {
        val small = TranscriptNameCorrector(listOf(contact("Mom"), contact("Chidi Okonkwo")))
        val phone = "TEXT CHIDI THAT I AM LATE"
        val merged = MacTextMerge.merge("Textman that I'm late.", phone, null, small::correct, small::nameSlot)
        assertEquals("Text Mom that I'm late.", merged.finalText)
    }

    @Test
    fun aMacSlotShorterThanTheSpanIsSplicedWhenTheTextEndsThere() {
        val merged = splice("Text Quill.", "TEXT AALIYAH NAKAMURA")
        assertEquals("Text Aaliyah Nakamura.", merged.finalText)
        assertEquals("TEXT AALIYAH NAKAMURA", merged.rawFull)
    }

    @Test
    fun aMacWordThatIsNotOneWholeTokenIsLeftAsHeard() {
        val merged = splice("Text 5:30, hi.", "TEXT CHIDI HI")
        assertEquals("Text 5:30, hi.", merged.finalText)
    }

    @Test
    fun theMacsEmptyTextStillFallsBackToThePhoneAndOnlyMacTextIsKept() {
        assertEquals("TEXT CHIDI HI", splice("", "TEXT CHIDI HI").rawFull)
        val macOnly = splice("Text Quill Anko, hi.", null)
        assertTrue(macOnly.usedMac)
    }

    @Test
    fun aThrowingSlotReaderKeepsTheUncorrectedMacText() {
        val merged =
            MacTextMerge.merge("Text Quill Anko, hi.", "TEXT CHIDI HI", null, spliceBias::correct) { error("boom") }
        assertTrue(merged.usedMac)
        assertEquals("Text Quill Anko, hi.", merged.finalText)
    }

    @Test
    fun thePhoneSlotIsReadFromThePhonesCorrectedText() {
        val seen = mutableListOf<String>()
        val merged =
            MacTextMerge.merge("Text Quill Anko, hi.", "TEXT CHEDI HI", null, { it.replace("CHEDI", "CHIDI") }) {
                seen += it
                spliceBias.nameSlot(it)
            }
        assertTrue(seen.any { it == "TEXT CHIDI HI" })
        assertEquals("Text Chidi, hi.", merged.finalText)
    }

    @Test
    fun aNameParakeetMergedIntoOneWordKeepsTheMessageWords() {
        val merged = splice("text Leonakimiori I'm late", "TEXT AALIYAH NAKAMURA I'M LATE")
        assertEquals("TEXT AALIYAH NAKAMURA I'M LATE", merged.rawFull)
        assertEquals("text Aaliyah Nakamura I'm late", merged.finalText)
    }

    @Test
    fun aCommaAfterAMergedNameStays() {
        val merged = splice("text Leonakimiori, I'm late", "TEXT AALIYAH NAKAMURA I'M LATE")
        assertEquals("TEXT AALIYAH NAKAMURA I'M LATE", merged.rawFull)
        assertEquals("text Aaliyah Nakamura, I'm late", merged.finalText)
    }

    @Test
    fun aNameTheMacSplitIntoMoreWordsLosesNoMessageWord() {
        val merged = splice("Text K Leo Nakimiori, I'm late.", "TEXT CHIDI I'M LATE")
        assertEquals("TEXT CHIDI I'M LATE", merged.rawFull)
        assertEquals("Text Chidi, I'm late.", merged.finalText)
    }

    @Test
    fun aNameAtTheEndOfTheTextIsSplicedWhenTheMacSlotRunsToTheEnd() {
        val merged = splice("Text Quill Anko", "TEXT CHIDI")
        assertEquals("TEXT CHIDI", merged.rawFull)
        assertEquals("Text Chidi", merged.finalText)
    }

    @Test
    fun noSpliceWhenTooManyMacWordsFollowAnEmptyPhoneTail() {
        val merged = splice("Text Quill Anko one two three four", "TEXT CHIDI")
        assertEquals("TEXT QUILL ANKO ONE TWO THREE FOUR", merged.rawFull)
        assertEquals("Text Quill Anko one two three four", merged.finalText)
    }

    @Test
    fun noSpliceWhenTheMacWordsAfterTheSlotDoNotMatchThePhonesTail() {
        val merged = splice("Text Quill Anko, call me later.", "TEXT CHIDI I'M LATE")
        assertEquals("TEXT QUILL ANKO CALL ME LATER", merged.rawFull)
        assertEquals("Text Quill Anko, call me later.", merged.finalText)
    }

    @Test
    fun noSpliceWhenTwoSpanLengthsAlign() {
        val merged = splice("Text Quill hi hi", "TEXT CHIDI HI")
        assertEquals("TEXT QUILL HI HI", merged.rawFull)
        assertEquals("Text Quill hi hi", merged.finalText)
    }
}
