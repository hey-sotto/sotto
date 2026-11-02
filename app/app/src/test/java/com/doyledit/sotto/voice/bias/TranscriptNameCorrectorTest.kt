// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.bias

import com.doyledit.sotto.tools.ContactEntry
import com.doyledit.sotto.tools.ContactNumber
import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * The strict slot-only name correction (issue #450). The book holds the investigation's
 * collisions (two Johns and a Jon, Sarah and Sara, Mom and Mo), and the negatives are the
 * investigation's adversarial utterances, which must never change.
 */
class TranscriptNameCorrectorTest {
    private fun contact(
        name: String,
        vararg nicknames: String,
    ) = ContactEntry(name, nicknames.toList(), listOf(ContactNumber("4155550100", "mobile")))

    private val book =
        listOf(
            contact("Mom"),
            contact("Dad"),
            contact("Jane Doe"),
            contact("John Smith"),
            contact("John Miller"),
            contact("Jon Baker"),
            contact("Sarah Lee"),
            contact("Sara Lopez"),
            contact("Mo Khan"),
            contact("José García"),
            contact("Mohammed Ali"),
            contact("Zoë Martin"),
            contact("Noah Brooks"),
        )

    private fun corrected(
        transcript: String,
        contacts: List<ContactEntry> = book,
    ) = TranscriptNameCorrector(contacts).correct(transcript)

    private fun assertUnchanged(
        transcript: String,
        contacts: List<ContactEntry> = book,
    ) = assertEquals(transcript, corrected(transcript, contacts))

    @Test
    fun theInvestigationNegativesAreNeverTouched() {
        for (
        negative in
        listOf(
            "CALL ME WHEN YOU LAND",
            "NEXT MONTH I'LL BE HOME",
            "THE TAX MAN IS COMING",
            "SET THE TABLE FOR DINNER",
            // What phrase hotwords turned two of them into.
            "THE TEXT MAN IS COMING",
            "SET A TABLE FOR DINNER",
        )
        ) {
            assertUnchanged(negative)
            assertUnchanged(negative, book + contact("Amy") + contact("Max") + contact("Tamara"))
        }
    }

    @Test
    fun theFusedTextmanBecomesTextMom() {
        assertEquals(
            "TEXT MOM THAT I'M ON MY WAY HOME",
            corrected("TEXTMAN THAT I'M ON MY WAY HOME", listOf(contact("Mom"), contact("Robert Boyle"))),
        )
        assertEquals("CALL MOM", corrected("CALLMUM", listOf(contact("Mom"))))
    }

    @Test
    fun theFusedScoreKeepsTheRivalRuleEvenForADifferentSoundingName() {
        // Scored whole, the shared TEXT prefix pulls every name closer: TEXTDAD is 0.31 from
        // TEXTMAN against TEXTMOM's 0.23, inside the rival margin, so this abstains.
        assertUnchanged("TEXTMAN THAT I'M ON MY WAY HOME", listOf(contact("Mom"), contact("Dad")))
    }

    @Test
    fun theFusedTextmanAbstainsWhenMeganIsAsClose() {
        assertUnchanged("TEXTMAN THAT I'M ON MY WAY HOME", listOf(contact("Mom"), contact("Megan")))
    }

    @Test
    fun anEnglishWordThatStartsWithTextIsNotAFusedCommand() {
        assertUnchanged("TEXTBOOK PRICES WENT UP", listOf(contact("Brook"), contact("Mom")))
        assertUnchanged("MY TEXTBOOK", listOf(contact("Brook")))
        assertUnchanged("CALLER ID IS OFF", listOf(contact("Lee")))
    }

    @Test
    fun aFusedWordLaterInTheSentenceIsNeverRewritten() {
        assertUnchanged("PLEASE TEXTMAN THAT I'M LATE", listOf(contact("Mom")))
    }

    @Test
    fun aNearSpellingAfterAnExactCommandIsCorrected() {
        assertEquals("TEXT MOM I'LL BE LATE", corrected("TEXT MUM I'LL BE LATE"))
        assertEquals("CALL MOM", corrected("CALL MA'AM"))
        assertEquals("CALL JOHN SMITH", corrected("CALL JOHN SMYTH"))
        assertEquals("CALL JOHN SMITH", corrected("CALL JON SMITH"))
        assertEquals("TEXT JANE DOE", corrected("TEXT JANE DOUGH"))
        assertEquals("SEND A MESSAGE TO SARAH LEE", corrected("SEND A MESSAGE TO SARA LEE"))
        assertEquals("CALL MOHAMMED", corrected("CALL MOHAMED"))
        assertEquals("TEXT ZOE MARTIN", corrected("TEXT ZOEY MARTIN"))
    }

    @Test
    fun twoJohnsNeverCollapseIntoOne() {
        // Already a name: the resolver asks which John.
        assertUnchanged("CALL JOHN")
        // JOHN and JON are rivals naming different people, so a mangled one is left alone.
        assertUnchanged("CALL JAHN")
        assertUnchanged("CALL JOH")
        // Without the Jon, a mangled John becomes the first name only, never a full name.
        val johns = listOf(contact("John Smith"), contact("John Miller"))
        assertEquals("CALL JOHN", corrected("CALL JAHN", johns))
    }

    @Test
    fun aShortSpanIsNeverRewritten() {
        assertUnchanged("CALL NO")
        assertUnchanged("CALL NO", listOf(contact("Noah")))
        assertUnchanged("TEXT ZO HI", listOf(contact("Zoe")))
    }

    @Test
    fun aPronounOrFillerInTheSlotIsNeverRewritten() {
        val withNames = listOf(contact("Mimi"), contact("Hera"), contact("Homer"))

        assertUnchanged("CALL ME", withNames)
        assertUnchanged("TEXT HER THAT I'M HERE", withNames)
        assertUnchanged("CALL HOME", withNames)
        assertUnchanged("TEXT THEM I'M LATE", listOf(contact("Thea")))
    }

    @Test
    fun aSameSoundingRivalForADifferentPersonAbstains() {
        assertUnchanged("TEXT SARRA I'M HERE", listOf(contact("Sarah"), contact("Sara")))
    }

    @Test
    fun aFarWordIsLeftAlone() {
        assertUnchanged("CALL THE PHARMACY")
        assertUnchanged("TEXT PORTUGAL THAT I'M LATE")
    }

    @Test
    fun aContactWithNoNumberIsNotACandidate() {
        val noNumber = ContactEntry("Mom")

        assertUnchanged("TEXT MUM I'M LATE", listOf(noNumber))
    }

    @Test
    fun anEmptyBookChangesNothing() {
        assertUnchanged("TEXT MUM I'M LATE", emptyList())
        assertUnchanged("", emptyList())
    }

    @Test
    fun nicknamesAreCandidates() {
        assertEquals("CALL BOB", corrected("CALL BOBB", listOf(contact("Robert Boyle", "Bob"))))
    }
}
