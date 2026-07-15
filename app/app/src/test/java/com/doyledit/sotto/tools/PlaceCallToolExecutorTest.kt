// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import org.junit.Assert.assertEquals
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

    private fun executor(
        granted: Boolean = true,
        placer: CallPlacer = RecordingPlacer(),
    ): PlaceCallToolExecutor =
        PlaceCallToolExecutor(
            permissions = { permission -> granted && permission == PlaceCallToolExecutor.CALL_PHONE_PERMISSION },
            caller = placer,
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
    fun placementErrorMapsToFailed() =
        runBlocking {
            val placer = RecordingPlacer().apply { throwOn = SecurityException("blocked") }
            val outcome = executor(placer = placer).execute("place_call", buildJsonObject { put("to", "+14155550123") })

            assertEquals("call_failed", (outcome as ToolOutcome.Failed).code)
            assertTrue(outcome.message.contains("blocked"))
        }
}
