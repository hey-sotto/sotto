// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** The runner the fast path uses: the handler's precheck and execute guard, with no control stream. */
class LocalToolRunnerTest {
    private class FakeExecutor : DeviceToolExecutor {
        var preparation: ToolPreparation? = null
        var outcome: ToolOutcome = ToolOutcome.Ok(buildJsonObject { put("started", true) })
        var failure: Throwable? = null
        val executed = mutableListOf<Pair<String, JsonElement>>()

        override suspend fun execute(
            tool: String,
            arguments: JsonElement,
        ): ToolOutcome {
            executed += tool to arguments
            failure?.let { throw it }
            return outcome
        }

        override suspend fun prepare(
            tool: String,
            arguments: JsonElement,
        ): ToolPreparation = preparation ?: ToolPreparation.Ready(arguments)
    }

    private val executor = FakeExecutor()
    private var enabled = setOf("set_timer", "toggle_setting")
    private var granted = setOf("alarms", "settings")
    private var elevated: ElevatedActionDecision = ElevatedActionDecision.Allow
    private val args: JsonObject = buildJsonObject { put("duration_seconds", JsonPrimitive(300)) }

    private val availability =
        object : ToolAvailability {
            override fun isEnabled(tool: String) = tool in enabled

            override fun snapshot() = CapabilitySnapshot(granted, shizuku = false)
        }
    private val runner = LocalToolRunner(availability, executor) { _, _ -> elevated }

    private fun grantTimer() {
        granted = setOf(requireNotNull(Capability.forTool("set_timer")))
    }

    @Test
    fun an_enabled_granted_tool_runs_once_through_the_executor() =
        runTest {
            grantTimer()

            val outcome = runner.run("set_timer", args)

            assertTrue(outcome is ToolOutcome.Ok)
            assertEquals(listOf("set_timer" to (args as JsonElement)), executor.executed)
        }

    @Test
    fun a_tool_the_owner_switched_off_never_reaches_the_executor() =
        runTest {
            grantTimer()
            enabled = emptySet()

            val outcome = runner.run("set_timer", args)

            assertEquals(ToolOutcome.Unavailable("not_enabled"), outcome)
            assertTrue(executor.executed.isEmpty())
        }

    @Test
    fun a_missing_capability_never_reaches_the_executor() =
        runTest {
            granted = emptySet()

            assertEquals(ToolOutcome.Unavailable("permission_missing"), runner.run("set_timer", args))
            assertTrue(executor.executed.isEmpty())
        }

    @Test
    fun a_throwing_executor_becomes_a_failed_outcome() =
        runTest {
            grantTimer()
            executor.failure = IllegalStateException("boom")

            val outcome = runner.run("set_timer", args)

            assertEquals(ToolOutcome.Failed("execution_failed", "boom"), outcome)
        }

    @Test
    fun an_elevated_tool_the_gate_blocks_does_not_execute() =
        runTest {
            elevated = ElevatedActionDecision.Block(ElevatedActionBlockReason.GrantMissing)

            val outcome = runner.run("toggle_setting", args)

            assertEquals(ToolOutcome.Unavailable("permission_missing"), outcome)
            assertTrue(executor.executed.isEmpty())
        }

    @Test
    fun prepare_is_true_only_for_a_ready_executor_on_an_available_tool() =
        runTest {
            grantTimer()
            assertTrue(runner.prepare("set_timer", args))

            executor.preparation = ToolPreparation.Unavailable("no_alarm_app")
            assertFalse(runner.prepare("set_timer", args))

            executor.preparation = ToolPreparation.Rejected(ToolOutcome.Failed("bad_args", "no"))
            assertFalse(runner.prepare("set_timer", args))

            executor.preparation = null
            enabled = emptySet()
            assertFalse(runner.prepare("set_timer", args))
        }
}
