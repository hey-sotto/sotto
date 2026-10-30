// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Unit tests for [RecipientResolver]: the wording the model reads when a recipient cannot be
 * used. The message is relayed off the phone, so it must never carry a phone number, and it
 * must not list an address book's worth of names.
 */
class RecipientResolverTest {
    private fun contact(
        name: String,
        number: String,
    ) = ContactEntry(name, emptyList(), listOf(ContactNumber(number, "mobile")))

    private fun resolver(
        vararg contacts: ContactEntry,
        contactsGranted: Boolean = true,
    ) = RecipientResolver(
        ContactResolver { contacts.toList() },
        { permission -> contactsGranted && permission == RecipientResolver.READ_CONTACTS_PERMISSION },
    )

    private fun rejection(recipient: Recipient) = (recipient as Recipient.Rejected).failure

    @Test
    fun anAmbiguousMessageListsLabelsAndNoNumbers() =
        runBlocking {
            val failure =
                rejection(
                    resolver(contact("Mom Smith", "415-555-0123"), contact("Mom Jones", "415-555-0124")).resolve("mom"),
                )

            assertEquals("ambiguous", failure.code)
            assertTrue(failure.message, failure.message.contains("\"Mom Smith (mobile)\", \"Mom Jones (mobile)\""))
            assertFalse(failure.message, failure.message.contains("555"))
        }

    @Test
    fun moreThanFiveMatchesIsTooManyToListAndNamesNobody() =
        runBlocking {
            val book = (1..6).map { contact("Sam Person$it", "415-555-010$it") }.toTypedArray()

            val failure = rejection(resolver(*book).resolve("sam"))

            assertEquals("ambiguous", failure.code)
            assertTrue(failure.message, failure.message.contains("too many"))
            assertFalse(failure.message, failure.message.contains("Person"))
            assertFalse(failure.message, failure.message.contains("555"))
        }

    @Test
    fun exactlyFiveMatchesAreStillListed() =
        runBlocking {
            val book = (1..5).map { contact("Sam Person$it", "415-555-010$it") }.toTypedArray()

            val failure = rejection(resolver(*book).resolve("sam"))

            assertTrue(failure.message, failure.message.contains("\"Sam Person5 (mobile)\""))
        }

    @Test
    fun aNameWithoutContactsAccessPointsAtTheToolsScreen() =
        runBlocking {
            val failure = rejection(resolver(contact("Mom", "415-555-0123"), contactsGranted = false).resolve("mom"))

            assertEquals("permission_missing", failure.code)
            assertTrue(failure.message, failure.message.contains("Tools screen"))
        }

    @Test
    fun oneContactWithManyNumbersAsksWhichKindNotWhichContact() =
        runBlocking {
            val kinds = listOf("mobile", "home", "work", "other", "main", "fax")
            val numbers = kinds.mapIndexed { i, kind -> ContactNumber("415-555-010$i", kind) }
            val many = ContactEntry("Mom", emptyList(), numbers)

            val failure = rejection(resolver(many).resolve("mom"))

            assertEquals("ambiguous", failure.code)
            assertTrue(failure.message, failure.message.contains("too many numbers"))
            assertTrue(failure.message, failure.message.contains("which kind"))
            assertFalse(failure.message, failure.message.contains("too many contacts"))
        }

    @Test
    fun aNumberInAFailureMessageIsMasked() =
        runBlocking {
            val failure = rejection(resolver().resolve("Pizza 555-0100"))

            assertEquals("bad_arguments", failure.code)
            assertFalse(failure.message, failure.message.contains("555"))
        }
}
