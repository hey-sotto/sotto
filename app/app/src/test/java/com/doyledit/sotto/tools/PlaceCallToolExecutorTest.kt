// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Unit tests for [PlaceCallToolExecutor] (docs/specs/tools.md section 6, `place_call`). They
 * drive the executor against a fake permission state and a fake [CallPlacer], covering the
 * `{to}` happy path, the permission-missing `unavailable` path (checked before parsing so a
 * missing grant never places a call), a malformed argument, and a placement error.
 */
class PlaceCallToolExecutorTest {
    private class RecordingPlacer : CallPlacer {
        val placed = mutableListOf<String>()
        var throwOn: Exception? = null

        override fun place(number: String) {
            throwOn?.let { throw it }
            placed.add(number)
        }
    }

    private var permissionRequests = 0
    private val michaelOne = ContactEntry("Michael Smith", emptyList(), listOf(ContactNumber("415-555-0101", "mobile")))
    private val michaelTwo = ContactEntry("Michael Jones", emptyList(), listOf(ContactNumber("415-555-0102", "mobile")))
    private val mom = ContactEntry("Mom", emptyList(), listOf(ContactNumber("(415) 555-0123", "mobile")))
    private val momTwoNumbers =
        ContactEntry(
            "Mom",
            emptyList(),
            listOf(ContactNumber("415-555-0123", "mobile"), ContactNumber("415-555-0124", "home")),
        )

    private fun executor(
        granted: Boolean = true,
        placer: CallPlacer = RecordingPlacer(),
        contacts: List<ContactEntry> = emptyList(),
        contactsGranted: Boolean = true,
        history: ContactHistory = ContactHistory.NONE,
    ): PlaceCallToolExecutor =
        PlaceCallToolExecutor(
            permissions = { permission ->
                (granted && permission == PlaceCallToolExecutor.CALL_PHONE_PERMISSION) ||
                    (contactsGranted && permission == RecipientResolver.READ_CONTACTS_PERMISSION)
            },
            caller = placer,
            contacts = ContactResolver { contacts },
            history = history,
            onCallPermissionNeeded = { permissionRequests++ },
        )

    @Test
    fun validNumberPlacesAndReturnsOk() =
        runBlocking {
            val placer = RecordingPlacer()
            val outcome = executor(placer = placer).execute("place_call", buildJsonObject { put("to", "+14155550123") })

            assertTrue(outcome is ToolOutcome.Ok)
            assertEquals(listOf("+14155550123"), placer.placed)
        }

    @Test
    fun permissionMissingIsUnavailableAndNeverPlaces() =
        runBlocking {
            val placer = RecordingPlacer()
            val args = buildJsonObject { put("to", "+14155550123") }
            val outcome = executor(granted = false, placer = placer).execute("place_call", args)

            assertEquals("permission_missing", (outcome as ToolOutcome.Unavailable).code)
            assertTrue("a missing permission never places a call", placer.placed.isEmpty())
        }

    @Test
    fun missingRecipientIsBadArguments() =
        runBlocking {
            val outcome = executor().execute("place_call", buildJsonObject { put("to", JsonNull) })

            assertEquals("bad_arguments", (outcome as ToolOutcome.Failed).code)
        }

    @Test
    fun aPlatformErrorThatEchoesTheNumberStaysRawOnThePhone() =
        runBlocking {
            val placer = RecordingPlacer().apply { throwOn = SecurityException("cannot dial +14155550123") }

            val outcome =
                executor(placer = placer).execute("place_call", buildJsonObject { put("to", "+14155550123") })

            assertEquals("cannot dial +14155550123", (outcome as ToolOutcome.Failed).message)
        }

    @Test
    fun placementErrorMapsToFailed() =
        runBlocking {
            val placer = RecordingPlacer().apply { throwOn = SecurityException("blocked") }
            val outcome = executor(placer = placer).execute("place_call", buildJsonObject { put("to", "+14155550123") })

            assertEquals("call_failed", (outcome as ToolOutcome.Failed).code)
            assertTrue(outcome.message.contains("blocked"))
        }

    @Test
    fun aContactNameIsResolvedToItsNumberBeforeDialing() =
        runBlocking {
            val placer = RecordingPlacer()
            val outcome =
                executor(placer = placer, contacts = listOf(mom))
                    .execute("place_call", buildJsonObject { put("to", "Mom") })

            assertTrue(outcome is ToolOutcome.Ok)
            assertEquals(listOf("4155550123"), placer.placed)
        }

    @Test
    fun anAmbiguousContactFailsWithChoicesAndNeverDials() =
        runBlocking {
            val placer = RecordingPlacer()
            val outcome =
                executor(placer = placer, contacts = listOf(momTwoNumbers))
                    .execute("place_call", buildJsonObject { put("to", "mom") })

            val failed = outcome as ToolOutcome.Failed
            assertEquals("ambiguous", failed.code)
            assertTrue(failed.message, failed.message.contains("\"Mom (mobile)\", \"Mom (home)\""))
            assertTrue(placer.placed.isEmpty())
        }

    @Test
    fun anUnknownContactIsBadArguments() =
        runBlocking {
            val outcome =
                executor(contacts = listOf(mom)).execute("place_call", buildJsonObject { put("to", "Grandma") })

            assertEquals("bad_arguments", (outcome as ToolOutcome.Failed).code)
        }

    @Test
    fun prepareResolvesBeforeTheConfirmationAndNamesTheRecipient() =
        runBlocking {
            val ready =
                executor(contacts = listOf(mom)).prepare("place_call", buildJsonObject { put("to", "mom") })
                    as ToolPreparation.Ready

            assertEquals(buildJsonObject { put("to", "4155550123") }, ready.arguments)
            assertEquals("Mom (mobile) 4155550123", ready.recipient)
        }

    @Test
    fun withoutCallPhoneAnAmbiguousNameIsStillAskedAbout() =
        runBlocking {
            val rejected =
                executor(granted = false, contacts = listOf(michaelOne, michaelTwo))
                    .prepare("place_call", buildJsonObject { put("to", "michael") }) as ToolPreparation.Rejected

            assertEquals("ambiguous", rejected.failure.code)
            assertEquals("no permission is asked for before the owner picks one", 0, permissionRequests)
        }

    @Test
    fun withoutCallPhoneAnUnknownNameIsBadArgumentsAndAsksForNothing() =
        runBlocking {
            val rejected =
                executor(granted = false, contacts = listOf(mom))
                    .prepare("place_call", buildJsonObject { put("to", "Grandma") }) as ToolPreparation.Rejected

            assertEquals("bad_arguments", rejected.failure.code)
            assertEquals(0, permissionRequests)
        }

    @Test
    fun withoutCallPhoneAResolvedContactRaisesTheRequestAndRejectsAsAnError() =
        runBlocking {
            val placer = RecordingPlacer()
            val args = buildJsonObject { put("to", "mom") }
            val executor = executor(granted = false, placer = placer, contacts = listOf(mom))

            val rejected = executor.prepare("place_call", args) as ToolPreparation.Rejected

            assertEquals("permission_missing", rejected.failure.code)
            assertEquals(1, permissionRequests)
            assertTrue(placer.placed.isEmpty())
            // The model relays this; it names neither the contact nor the number.
            assertEquals(PlaceCallToolExecutor.PERMISSION_PROMPTED_MESSAGE, rejected.failure.message)
            assertFalse(rejected.failure.message.contains("Mom"))
            assertFalse(rejected.failure.message.contains("4155550123"))
        }

    @Test
    fun withoutCallPhoneACallWithNoUsableToKeepsItsBadArgumentsAndAsksForNothing() =
        runBlocking {
            val executor = executor(granted = false)

            for (args in listOf(buildJsonObject { }, buildJsonObject { put("to", JsonNull) })) {
                val rejected = executor.prepare("place_call", args) as ToolPreparation.Rejected

                assertEquals("bad_arguments", rejected.failure.code)
            }
            assertEquals(0, permissionRequests)
        }

    @Test
    fun withoutCallPhoneANumberRaisesTheRequestToo() =
        runBlocking {
            val rejected =
                executor(granted = false).prepare("place_call", buildJsonObject { put("to", "+14155550123") })
                    as ToolPreparation.Rejected

            assertEquals("permission_missing", rejected.failure.code)
            assertEquals(1, permissionRequests)
        }

    @Test
    fun prepareRejectsAnAmbiguousContactSoNoCardIsShown() =
        runBlocking {
            val rejected =
                executor(contacts = listOf(momTwoNumbers)).prepare("place_call", buildJsonObject { put("to", "mom") })
                    as ToolPreparation.Rejected

            assertEquals("ambiguous", rejected.failure.code)
        }

    @Test
    fun aPlacedCallCountsTowardTheContactHistory() =
        runBlocking {
            val history = RecordingContactHistory()

            executor(contacts = listOf(mom.copy(key = "mom-key")), history = history)
                .execute("place_call", buildJsonObject { put("to", "4155550123") })

            assertEquals(listOf("mom-key"), history.recorded)
        }

    @Test
    fun aCallThatFailedCountsNothing() =
        runBlocking {
            val history = RecordingContactHistory()
            val placer = RecordingPlacer().apply { throwOn = IllegalStateException("blocked") }

            executor(placer = placer, contacts = listOf(mom.copy(key = "mom-key")), history = history)
                .execute("place_call", buildJsonObject { put("to", "Mom") })

            assertTrue(history.recorded.isEmpty())
        }
}
