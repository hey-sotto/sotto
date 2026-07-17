// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.put
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Unit tests for [FlashlightToolExecutor] (docs/specs/tools.md section 6, `toggle_flashlight`).
 * They drive the executor against a fake [Torch] seam, covering the `{on}` happy path, a
 * missing or malformed argument, the no-flash `unavailable` mapping, and a generic failure.
 */
class FlashlightToolExecutorTest {
    private class FakeTorch : Torch {
        val calls = mutableListOf<Boolean>()
        var throwOn: Exception? = null

        override fun setEnabled(on: Boolean) {
            throwOn?.let { throw it }
            calls.add(on)
        }
    }

    @Test
    fun turningOnReturnsOkAndDrivesTheTorch() =
        runBlocking {
            val torch = FakeTorch()
            val outcome =
                FlashlightToolExecutor(torch).execute("toggle_flashlight", buildJsonObject { put("on", true) })

            assertTrue(outcome is ToolOutcome.Ok)
            assertEquals(listOf(true), torch.calls)
            val on = (outcome as ToolOutcome.Ok).output.jsonObject["on"] as JsonPrimitive
            assertEquals(true, on.booleanOrNull)
        }

    @Test
    fun missingOnIsBadArguments() =
        runBlocking {
            val torch = FakeTorch()
            val outcome = FlashlightToolExecutor(torch).execute("toggle_flashlight", buildJsonObject { })

            assertEquals("bad_arguments", (outcome as ToolOutcome.Failed).code)
            assertTrue("nothing toggles on bad arguments", torch.calls.isEmpty())
        }

    @Test
    fun nonObjectArgumentsAreBadArguments() =
        runBlocking {
            val outcome = FlashlightToolExecutor(FakeTorch()).execute("toggle_flashlight", JsonNull)

            assertEquals("bad_arguments", (outcome as ToolOutcome.Failed).code)
        }

    @Test
    fun noFlashUnitMapsToUnavailable() =
        runBlocking {
            val torch = FakeTorch().apply { throwOn = NoFlashUnitException() }
            val outcome =
                FlashlightToolExecutor(torch).execute("toggle_flashlight", buildJsonObject { put("on", true) })

            assertEquals("no_flash", (outcome as ToolOutcome.Unavailable).code)
        }

    @Test
    fun torchErrorMapsToFailed() =
        runBlocking {
            val torch = FakeTorch().apply { throwOn = IllegalStateException("camera busy") }
            val outcome =
                FlashlightToolExecutor(torch).execute("toggle_flashlight", buildJsonObject { put("on", false) })

            assertEquals("flashlight_failed", (outcome as ToolOutcome.Failed).code)
            assertTrue(outcome.message.contains("camera busy"))
        }
}
