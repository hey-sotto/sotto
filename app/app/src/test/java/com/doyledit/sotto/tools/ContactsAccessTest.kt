// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** When sotto asks for contacts, and what it says when the answer is no. */
class ContactsAccessTest {
    @Test
    fun aHeldGrantAsksForNothing() {
        assertEquals(ContactsAccess.Step.None, ContactsAccess.step(granted = true, blocked = false))
        assertEquals(ContactsAccess.Step.None, ContactsAccess.step(granted = true, blocked = true))
    }

    @Test
    fun aMissingGrantAsksWithTheSystemDialog() {
        assertEquals(ContactsAccess.Step.Ask, ContactsAccess.step(granted = false, blocked = false))
    }

    @Test
    fun aGrantTheSystemWillNotAskForAgainOpensSettings() {
        assertEquals(ContactsAccess.Step.OpenSettings, ContactsAccess.step(granted = false, blocked = true))
    }

    @Test
    fun theDeniedMessageSaysWhatDoesNotWork() {
        val text = ContactsAccess.deniedMessage(blocked = false)

        assertTrue(text, text.contains("names"))
        assertTrue(text, text.contains("number"))
    }

    @Test
    fun aBlockedDenialSaysWhereToAllowIt() {
        val text = ContactsAccess.deniedMessage(blocked = true)

        assertTrue(text, text.contains("settings", ignoreCase = true))
        assertFalse(ContactsAccess.deniedMessage(blocked = false).contains("settings", ignoreCase = true))
    }

    @Test
    fun theDeniedMessageHasNoEmDash() {
        assertTrue(ContactsAccess.deniedMessage(blocked = true).none { it.code == EM_DASH })
    }

    @Test
    fun aNameLookupWithoutAccessAsksTheOwnerToAllowIt() =
        runBlocking {
            var asked = 0
            val resolver =
                RecipientResolver(ContactResolver { emptyList() }, { false }, onContactsNeeded = { asked++ })

            val result = resolver.resolve("mom")

            assertEquals("permission_missing", (result as Recipient.Rejected).failure.code)
            assertEquals(1, asked)
        }

    @Test
    fun aNumberNeverAsksForContacts() =
        runBlocking {
            var asked = 0
            val resolver =
                RecipientResolver(ContactResolver { emptyList() }, { false }, onContactsNeeded = { asked++ })

            val result = resolver.resolve("415-555-0123")

            assertTrue(result is Recipient.Resolved)
            assertEquals(0, asked)
        }

    @Test
    fun aGrantedLookupNeverAsks() =
        runBlocking {
            var asked = 0
            val resolver =
                RecipientResolver(ContactResolver { emptyList() }, { true }, onContactsNeeded = { asked++ })

            resolver.resolve("mom")

            assertEquals(0, asked)
        }

    @Test
    fun aNameThatIsNotFoundMentionsASharedSubsetOfContacts() =
        runBlocking {
            val resolver = RecipientResolver(ContactResolver { emptyList() }, { true })

            val failure = (resolver.resolve("mom") as Recipient.Rejected).failure

            assertEquals("bad_arguments", failure.code)
            assertTrue(failure.message, failure.message.contains("shared", ignoreCase = true))
        }

    @Test
    fun aRequestRaisedInTheBackgroundIsTakenOnceWhenTheScreenReturns() {
        ContactsAccessRequests.takePending()
        ContactsAccessRequests.raise()

        assertTrue(ContactsAccessRequests.takePending())
        assertFalse(ContactsAccessRequests.takePending())
    }

    private companion object {
        const val EM_DASH = 0x2014
    }
}
