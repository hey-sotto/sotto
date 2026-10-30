// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Unit tests for [ContactResolver] (docs/specs/tools.md section 6.2, contacts): numbers are
 * normalized and used as is, names match exactly then by unique prefix ignoring case, accents,
 * and emoji, and anything that fits more than one number is put back as a choice, never guessed.
 */
class ContactResolverTest {
    private fun contact(
        name: String,
        vararg numbers: Pair<String, String>,
        nickname: String? = null,
    ) = ContactEntry(name, listOfNotNull(nickname), numbers.map { (label, number) -> ContactNumber(number, label) })

    private fun resolver(vararg contacts: ContactEntry) = ContactResolver { contacts.toList() }

    private val book =
        arrayOf(
            contact("Mom", "mobile" to "+1 (415) 555-0123"),
            contact("José García", "mobile" to "415-555-0199"),
            contact("Dad ❤️", "home" to "415.555.0111"),
            contact("Robert Boyle", "work" to "415-555-0142", nickname = "Bob"),
        )

    private fun number(
        e164: String,
        label: String,
    ) = ContactResolution.Number(e164, label)

    @Test
    fun resolvesRealWorldInputs() {
        val cases =
            listOf(
                "mom" to number("+14155550123", "Mom (mobile)"),
                "Mom " to number("+14155550123", "Mom (mobile)"),
                "MOM" to number("+14155550123", "Mom (mobile)"),
                "José" to number("4155550199", "José García (mobile)"),
                "jose garcia" to number("4155550199", "José García (mobile)"),
                "JOSÉ GARCÍA" to number("4155550199", "José García (mobile)"),
                "dad" to number("4155550111", "Dad ❤️ (home)"),
                "Dad ❤️" to number("4155550111", "Dad ❤️ (home)"),
                "bob" to number("4155550142", "Robert Boyle (work)"),
                "+1 (415) 555-0123" to number("+14155550123", "+14155550123"),
                "415.555.0123" to number("4155550123", "4155550123"),
                "  415 555 0123  " to number("4155550123", "4155550123"),
                "+44 20 7946 0958" to number("+442079460958", "+442079460958"),
            )
        val resolver = resolver(*book)
        for ((input, expected) in cases) {
            assertEquals("resolving \"$input\"", expected, resolver.resolve(input))
        }
    }

    @Test
    fun aNumberNeverReadsTheContactBook() {
        val resolver = ContactResolver { error("the contact book must not be read for a number") }

        assertEquals(number("+14155550123", "+14155550123"), resolver.resolve("+1 415 555 0123"))
    }

    @Test
    fun aNameWithDigitsAndLettersIsAName() {
        val resolver = resolver(contact("7-Eleven", "work" to "415-555-0100"))

        assertEquals(number("4155550100", "7-Eleven (work)"), resolver.resolve("7-eleven"))
    }

    @Test
    fun twoNumbersIsAmbiguousWithLabels() {
        val resolver =
            resolver(contact("Mom", "mobile" to "415-555-0123", "home" to "415-555-0124"))

        assertEquals(
            ContactResolution.Ambiguous(listOf("Mom (mobile)", "Mom (home)")),
            resolver.resolve("mom"),
        )
    }

    @Test
    fun twoContactsIsAmbiguous() {
        val resolver =
            resolver(
                contact("Mom Smith", "mobile" to "415-555-0123"),
                contact("Mom Jones", "mobile" to "415-555-0124"),
            )

        assertEquals(
            ContactResolution.Ambiguous(listOf("Mom Smith (mobile)", "Mom Jones (mobile)")),
            resolver.resolve("mom"),
        )
    }

    @Test
    fun anExactNameBeatsALongerNameItPrefixes() {
        val resolver =
            resolver(
                contact("Mom", "mobile" to "415-555-0123"),
                contact("Mom Smith", "mobile" to "415-555-0124"),
            )

        assertEquals(number("4155550123", "Mom (mobile)"), resolver.resolve("mom"))
    }

    @Test
    fun aNameMatchesOnWholeLeadingWordsNeverPartOfAWord() {
        val resolver =
            resolver(
                contact("Margaret Hale", "mobile" to "415-555-0123"),
                contact("Marcus Webb", "mobile" to "415-555-0124"),
                contact("Daniela Cruz", "mobile" to "415-555-0125"),
                contact("Alice Wong", "mobile" to "415-555-0126"),
                contact("José García", "mobile" to "415-555-0127"),
            )

        assertEquals(number("4155550123", "Margaret Hale (mobile)"), resolver.resolve("margaret"))
        assertEquals(number("4155550127", "José García (mobile)"), resolver.resolve("jose"))
        assertEquals(number("4155550127", "José García (mobile)"), resolver.resolve("Jose Garcia"))
        // A fragment of a word is not a name: "text Dan" must not text Daniela.
        for (fragment in listOf("dan", "marg", "mar", "al", "m", "d", "garc")) {
            assertEquals("\"$fragment\"", ContactResolution.NotFound, resolver.resolve(fragment))
        }
    }

    @Test
    fun aSharedFirstWordIsAmbiguousNotGuessed() {
        val resolver =
            resolver(
                contact("Alex Rivera", "mobile" to "415-555-0123"),
                contact("Alex Chen", "mobile" to "415-555-0124"),
            )

        assertTrue(resolver.resolve("alex") is ContactResolution.Ambiguous)
        assertEquals(number("4155550124", "Alex Chen (mobile)"), resolver.resolve("alex chen"))
    }

    @Test
    fun unknownNameIsNotFound() {
        assertEquals(ContactResolution.NotFound, resolver(*book).resolve("Grandma"))
        assertEquals(ContactResolution.NotFound, resolver().resolve("Mom"))
    }

    @Test
    fun aNameOfOnlyEmojiIsNeverAMatch() {
        // A normally named contact is in the book, so an empty folded name that slipped through the
        // guard would match something (every name starts with the empty string).
        val resolver =
            resolver(
                contact("❤️", "mobile" to "415-555-0123"),
                contact("Mom", "mobile" to "415-555-0124"),
            )

        assertEquals(ContactResolution.NotFound, resolver.resolve("👍"))
        assertEquals(ContactResolution.NotFound, resolver.resolve("   "))
    }

    @Test
    fun aContactWithNoNumberIsNotACandidate() {
        assertEquals(ContactResolution.NotFound, resolver(contact("Mom")).resolve("mom"))
    }

    @Test
    fun theSameNumberStoredTwiceIsNotAmbiguous() {
        val resolver =
            resolver(contact("Mom", "mobile" to "+1 (415) 555-0123", "mobile" to "415-555-0123"))

        assertEquals(number("+14155550123", "Mom (mobile)"), resolver.resolve("mom"))
    }

    @Test
    fun anOfferedChoiceResolvesWhenTheModelRepeatsIt() {
        val resolver =
            resolver(contact("Mom", "mobile" to "415-555-0123", "home" to "415-555-0124"))

        assertEquals(number("4155550124", "Mom (home)"), resolver.resolve("Mom (home)"))
        assertEquals(number("4155550123", "Mom (mobile)"), resolver.resolve("mom mobile"))
    }

    @Test
    fun choicesThatWouldReadTheSameAreNumberedNeverShownAsDigits() {
        val resolver =
            resolver(
                contact("Mom", "mobile" to "415-555-0124"),
                contact("Mom", "mobile" to "415-555-0123"),
            )

        val ambiguous = resolver.resolve("mom") as ContactResolution.Ambiguous
        // Numbered by a stable sort on the number, so the same book always gives the same ordinals.
        assertEquals(listOf("Mom (mobile 2)", "Mom (mobile 1)"), ambiguous.choices)
        assertTrue(ambiguous.choices.none { choice -> "555" in choice })
        assertEquals(number("4155550124", "Mom (mobile 2)"), resolver.resolve("Mom (mobile 2)"))
        assertEquals(number("4155550123", "Mom (mobile 1)"), resolver.resolve("mom mobile 1"))
        // The un-numbered label is still ambiguous, never a guess.
        assertTrue(resolver.resolve("Mom (mobile)") is ContactResolution.Ambiguous)
    }

    @Test
    fun aContactWithSeveralNicknamesAnswersToEach() {
        val robert = ContactEntry("Robert Boyle", listOf("Bob", "Bobby"), listOf(ContactNumber("415-555-0142", "work")))
        val resolver = resolver(robert)

        assertEquals(number("4155550142", "Robert Boyle (work)"), resolver.resolve("bob"))
        assertEquals(number("4155550142", "Robert Boyle (work)"), resolver.resolve("bobby"))
    }
}
