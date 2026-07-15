// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.put
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Unit tests for [MediaToolExecutor] (docs/specs/tools.md section 6, `media_control`). They
 * drive the executor against a fake [MediaTransport] seam, covering each valid action, a
 * missing action, an action outside the enum, and a dispatch error.
 */
class MediaToolExecutorTest {
    private class FakeTransport : MediaTransport {
        val dispatched = mutableListOf<MediaAction>()
        var throwOn: Exception? = null

        override fun dispatch(action: MediaAction) {
            throwOn?.let { throw it }
            dispatched.add(action)
        }
    }

    @Test
    fun eachActionDispatches() =
        runBlocking {
            for (action in MediaAction.entries) {
                val transport = FakeTransport()
                val args = buildJsonObject { put("action", action.wire) }
                val outcome = MediaToolExecutor(transport).execute("media_control", args)

                assertTrue(outcome is ToolOutcome.Ok)
                assertEquals(listOf(action), transport.dispatched)
                val reported = (outcome as ToolOutcome.Ok).output.jsonObject["action"] as JsonPrimitive
                assertEquals(action.wire, reported.contentOrNull)
            }
        }

    @Test
    fun missingActionIsBadArguments() =
        runBlocking {
            val outcome = MediaToolExecutor(FakeTransport()).execute("media_control", buildJsonObject { })

            assertEquals("bad_arguments", (outcome as ToolOutcome.Failed).code)
        }

    @Test
    fun unknownActionIsBadArguments() =
        runBlocking {
            val transport = FakeTransport()
            val outcome =
                MediaToolExecutor(transport).execute("media_control", buildJsonObject { put("action", "rewind") })

            assertEquals("bad_arguments", (outcome as ToolOutcome.Failed).code)
            assertTrue("an unknown action never dispatches", transport.dispatched.isEmpty())
        }

    @Test
    fun dispatchErrorMapsToFailed() =
        runBlocking {
            val transport = FakeTransport().apply { throwOn = IllegalStateException("no session") }
            val outcome =
                MediaToolExecutor(transport).execute("media_control", buildJsonObject { put("action", "play") })

            assertEquals("media_failed", (outcome as ToolOutcome.Failed).code)
        }
}
