// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.bias

import com.doyledit.sotto.tools.ContactEntry
import com.doyledit.sotto.tools.ContactNumber
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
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
        assertEquals("CALL MOHAMMED", corrected("CALL MOHAMED"))
        assertEquals("TEXT ZOE MARTIN", corrected("TEXT ZOEY MARTIN"))
    }

    @Test
    fun aSlotOpeningWithASavedFirstNameIsLeftForTheResolver() {
        // The first word already names someone, so the resolver decides (and asks when the first
        // name is shared). Correcting the surname here is given up on purpose: it comes back as
        // not found, which is safe, where a guess could pick a person nobody named.
        assertUnchanged("CALL JOHN SMYTH")
        assertUnchanged("CALL JON SMITH")
        assertUnchanged("TEXT JANE DOUGH")
        assertUnchanged("SEND A MESSAGE TO SARA LEE")
    }

    @Test
    fun aSharedFirstNameFollowedByTheMessageNeverBecomesOnePerson() {
        // Each of these turned the first message word into a surname nobody said, picking one of
        // two people silently and eating a word of the message.
        val cases =
            listOf(
                "TEXT BEN CAN YOU GRAB MILK" to listOf("Ben Kane", "Ben Lee"),
                "CALL MIKE WILL YOU" to listOf("Mike Williams", "Mike Davis"),
                "TEXT TOM HOW ARE YOU" to listOf("Tom Howe", "Tom Baker"),
                "TEXT JOHN NEED YOU HOME" to listOf("John Reed", "John Smith"),
                "TEXT DAN BE THERE SOON" to listOf("Dan Bee", "Dan Ortiz"),
            )
        for ((transcript, names) in cases) assertUnchanged(transcript, names.map { contact(it) })
    }

    @Test
    fun aNearSpellingOfAFirstNameBecomesTheFirstNameAlone() {
        // Only the first word changes, to a saved first name: no surname is added and no word of
        // the message is eaten, so the resolver still asks when two people share the name.
        val cases =
            listOf(
                Triple("TEXT BENN CAN YOU GRAB MILK", listOf("Ben Kane", "Ben Lee"), "TEXT BEN CAN YOU GRAB MILK"),
                Triple("TEXT TOMMY HOW ARE YOU", listOf("Tom Howe", "Tom Baker"), "TEXT TOM HOW ARE YOU"),
                Triple("TEXT JOHNNY NEED YOU HOME", listOf("John Reed", "John Smith"), "TEXT JOHN NEED YOU HOME"),
                Triple("TEXT MICK WILL YOU", listOf("Mike Williams"), "TEXT MIKE WILL YOU"),
                Triple("CALL DANNY BE THERE SOON", listOf("Dan Bee"), "CALL DAN BE THERE SOON"),
            )
        for ((transcript, names, expected) in cases) {
            assertEquals(transcript, expected, corrected(transcript, names.map { contact(it) }))
        }
    }

    @Test
    fun aNameSavedAsHeardIsLeftForTheResolver() {
        assertUnchanged("TEXT TOMMY HOW ARE YOU", listOf(contact("Tom Howe"), contact("Tommy Lee")))
    }

    @Test
    fun aTwoWordSpanIsNeverRewritten() {
        // Only the first word may change; a misheard surname stays as heard.
        assertEquals("TEXT ZOE MARTEN", corrected("TEXT ZOEY MARTEN"))
        assertUnchanged("TEXT ZOE MARTEN")
        assertUnchanged("CALL JOHN SMYTH")
    }

    @Test
    fun aSingleBenFollowedByTheMessageIsLeftForTheResolver() {
        assertUnchanged("TEXT BEN CAN YOU GRAB MILK", listOf(contact("Ben Kane")))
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
        val people = listOf(contact("Hiss"), contact("Theyo"), contact("Eve Ryan"), contact("Simon"), contact("Anya"))
        for (
        pronoun in
        listOf(
            "HIS", "HERS", "THEY", "THEIR", "HIMSELF", "HERSELF", "EVERYONE", "EVERYBODY", "SOMEONE", "ANYONE",
        )
        ) {
            assertUnchanged("CALL $pronoun BACK", people)
            assertUnchanged("TEXT $pronoun THAT I'M LATE", people)
        }
    }

    @Test
    fun aFusedCallNeedsTheNameItselfToBeClose() {
        // A surname that starts with "Call" shares four letters with every CALL<name>, so the
        // whole-token score alone would turn it into a call command.
        assertUnchanged("CALLAHAN SAID HE'D BE LATE", listOf(contact("Anna"), contact("Mom")))
        assertUnchanged("CALLAHAN SAID HE'D BE LATE", listOf(contact("Anna Smith"), contact("Mom")))
        assertUnchanged("CALLAWAY GOLF IS ON SALE", listOf(contact("Amy"), contact("Dad")))
        assertUnchanged("CALLAWAY GOLF IS ON SALE", listOf(contact("Amy")))
        assertEquals("CALL MOM", corrected("CALLMUM", listOf(contact("Mom"))))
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

    private val slotBook =
        listOf(
            contact("Mom"),
            contact("Aaliyah Nakamura"),
            contact("Dr Okafor"),
            contact("Ben Kane"),
            contact("Ben Ortiz"),
            contact("Robert Boyle", "Bobby B"),
        )

    private fun slot(text: String) = TranscriptNameCorrector(slotBook).nameSlot(text)

    @Test
    fun aSlotWhoseFirstWordIsASavedFirstWordResolvesToThatWord() {
        val slot = slot("TEXT MOM I AM LATE")!!
        assertEquals(1, slot.start)
        assertEquals(listOf("MOM"), slot.resolved)
        assertEquals(4, slot("SEND A MESSAGE TO BEN CAN YOU")!!.start)
    }

    @Test
    fun aFullSavedNameAtTheStartOfTheSlotIsTheWholeSpan() {
        assertEquals(listOf("AALIYAH", "NAKAMURA"), slot("CALL AALIYAH NAKAMURA NOW")!!.resolved)
        assertEquals(listOf("BOBBY", "B"), slot("TEXT BOBBY B HI")!!.resolved)
        assertEquals(listOf("AALIYAH"), slot("TEXT AALIYAH HI")!!.resolved)
    }

    @Test
    fun aTitleLedSlotResolvesOnlyOnAFullSavedName() {
        assertEquals(listOf("DOCTOR", "OKAFOR"), slot("CALL DOCTOR OKAFOR")!!.resolved)
        assertNull(slot("CALL DOCTOR ARCAFER")!!.resolved)
    }

    @Test
    fun aBareTitleAbbreviationNeverResolvesAsAContactName() {
        assertNull(slot("CALL DR SMITH")!!.resolved)
        assertEquals(listOf("DR", "OKAFOR"), slot("CALL DR OKAFOR")!!.resolved)
    }

    @Test
    fun aSlotThatNamesNoOneHasNoResolvedSpan() {
        assertNull(slot("TEXT K LEONAKIMIORI HI")!!.resolved)
        assertNull(slot("CALL ME WHEN YOU LAND")!!.resolved)
        assertEquals(1, slot("TEXT K LEONAKIMIORI HI")!!.start)
    }

    @Test
    fun noCommandOrAnEmptySlotHasNoNameSlot() {
        assertNull(slot("SET A TIMER FOR FIVE MINUTES"))
        assertNull(slot("TEXTMAN THAT I AM LATE"))
        assertNull(slot("CALL"))
        assertNull(TranscriptNameCorrector(emptyList()).nameSlot("CALL MOM"))
    }
}
