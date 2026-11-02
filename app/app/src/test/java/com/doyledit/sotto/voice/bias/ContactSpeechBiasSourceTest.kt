// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.bias

import com.doyledit.sotto.tools.ContactEntry
import com.doyledit.sotto.tools.ContactHistory
import com.doyledit.sotto.tools.ContactNumber
import com.doyledit.sotto.tools.ContactUse
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Each capture's bias (issue #450): command phrases always, contact names only with
 * `READ_CONTACTS`, and a book that cannot be read never costs the owner dictation.
 */
class ContactSpeechBiasSourceTest {
    private val mom = ContactEntry("Mom", numbers = listOf(ContactNumber("4155550100", "mobile")))

    private fun source(
        granted: Boolean = true,
        book: () -> List<ContactEntry> = { listOf(mom) },
    ) = ContactSpeechBiasSource(
        contacts = { book() },
        history =
            object : ContactHistory {
                override fun uses(): Map<String, ContactUse> = emptyMap()

                override fun record(contactKey: String) = Unit
            },
        permissions = { granted },
    )

    @Test
    fun withContactsAccessItBoostsNamesAndCorrects() {
        val bias = source().current()

        assertTrue("TEXT MOM" in bias.phrases)
        assertTrue(bias.hotwords.startsWith("SET A TIMER/SET AN ALARM/REMIND ME/"))
        assertEquals("TEXT MOM I'M LATE", bias.correct("TEXT MUM I'M LATE"))
    }

    @Test
    fun withoutContactsAccessItIsCommandPhrasesOnly() {
        val bias = source(granted = false, book = { error("the book must not be read") }).current()

        assertEquals(HotwordPhrases.COMMAND_PHRASES, bias.phrases)
        assertEquals("TEXT MUM I'M LATE", bias.correct("TEXT MUM I'M LATE"))
    }

    @Test
    fun anUnreadableBookFallsBackToCommandPhrases() {
        val bias = source(book = { throw SecurityException("revoked") }).current()

        assertEquals(HotwordPhrases.COMMAND_PHRASES, bias.phrases)
    }

    @Test
    fun theBookIsReadAgainForEveryCapture() {
        var book = listOf(mom)
        val source = source(book = { book })

        source.current()
        book = listOf(mom, ContactEntry("Dad", numbers = listOf(ContactNumber("4155550111", "home"))))

        assertTrue("TEXT DAD" in source.current().phrases)
    }

    @Test
    fun aYesOrNoCaptureNeverAsksTheSourceAndIsUnbiased() {
        var asked = 0
        val source = SpeechBiasSource { asked++.let { SpeechBias(listOf("TEXT MOM")) } }

        assertEquals(SpeechBias.NONE, source.forCapture(contactBias = false))
        assertEquals("the contact book is not read for a yes or no", 0, asked)

        assertEquals(listOf("TEXT MOM"), source.forCapture(contactBias = true).phrases)
        assertEquals(1, asked)
    }

    @Test
    fun aFailingSourceMeansNoBiasNotNoDictation() {
        val failing = SpeechBiasSource { error("provider crashed") }

        assertEquals(SpeechBias.NONE, failing.forCapture(contactBias = true))
    }
}
