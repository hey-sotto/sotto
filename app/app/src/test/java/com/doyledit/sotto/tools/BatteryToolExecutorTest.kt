// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.intOrNull
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Unit tests for [BatteryToolExecutor] (docs/specs/tools.md section 6, `get_battery`). They
 * drive the executor against a fake [BatteryStatus] seam, covering the no-argument read and a
 * read error mapping to `error`.
 */
class BatteryToolExecutorTest {
    @Test
    fun readReturnsLevelAndChargingState() =
        runBlocking {
            val executor = BatteryToolExecutor { BatterySnapshot(levelPercent = 42, charging = true) }
            val outcome = executor.execute("get_battery", buildJsonObject { })

            assertTrue(outcome is ToolOutcome.Ok)
            val output = (outcome as ToolOutcome.Ok).output.jsonObject
            assertEquals(42, (output["level_percent"] as JsonPrimitive).intOrNull)
            assertEquals(true, (output["charging"] as JsonPrimitive).booleanOrNull)
        }

    @Test
    fun readErrorMapsToFailed() =
        runBlocking {
            val executor = BatteryToolExecutor { throw IllegalStateException("no gauge") }
            val outcome = executor.execute("get_battery", buildJsonObject { })

            assertEquals("battery_read_failed", (outcome as ToolOutcome.Failed).code)
            assertTrue(outcome.message.contains("no gauge"))
        }
}
