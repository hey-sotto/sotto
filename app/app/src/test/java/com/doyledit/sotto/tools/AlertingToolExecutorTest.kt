// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import com.doyledit.sotto.notify.AlertCenter
import com.doyledit.sotto.notify.RecordingNotifier
import com.doyledit.sotto.notify.SottoAlert
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.IOException

/**
 * Unit tests for [AlertingToolExecutor], the decorator that tells the user when a device action
 * they asked for did not happen (issue #301). The failure is otherwise only in the Mac's reply,
 * which the user may never be looking at; the alert is the only thing that reaches them.
 */
class AlertingToolExecutorTest {
    private val notifier = RecordingNotifier()

    private fun alerting(delegate: DeviceToolExecutor) = AlertingToolExecutor(delegate, AlertCenter(notifier))

    @Test
    fun aFailedActionAlertsTheUser() =
        runTest {
            val failing = DeviceToolExecutor { _, _ -> ToolOutcome.Failed("timer_failed", "No clock app answered.") }

            val outcome = alerting(failing).execute("set_timer", JsonNull)

            assertEquals(ToolOutcome.Failed("timer_failed", "No clock app answered."), outcome)
            assertEquals(SottoAlert.ActionFailed("set_timer", "No clock app answered."), notifier.posted.single())
        }

    @Test
    fun anActionThatSucceededAlertsNothing() =
        runTest {
            val ok = DeviceToolExecutor { _, _ -> ToolOutcome.Ok(buildJsonObject { put("ran", true) }) }

            alerting(ok).execute("set_timer", JsonNull)

            assertTrue(notifier.posted.isEmpty())
        }

    @Test
    fun anUnavailableToolAlertsNothing() =
        runTest {
            // Not enabled or not granted is a standing configuration answer, not a failure worth
            // pulling out of the conversation.
            val unavailable = DeviceToolExecutor { _, _ -> ToolOutcome.Unavailable("permission_missing") }

            alerting(unavailable).execute("set_timer", JsonNull)

            assertTrue(notifier.posted.isEmpty())
        }

    @Test
    fun anExecutorThatThrewAlertsAndStillPropagates() =
        runTest {
            val throwing = DeviceToolExecutor { _, _ -> throw IOException("the clock app is gone") }

            val thrown = runCatching { alerting(throwing).execute("set_timer", JsonNull) }.exceptionOrNull()

            assertTrue("the handler still maps this to a terminal result", thrown is IOException)
            assertEquals(SottoAlert.ActionFailed("set_timer", "the clock app is gone"), notifier.posted.single())
        }

    @Test
    fun aCancelledActionAlertsNothing() =
        runTest {
            // A barge-in or a turn.cancel abandons the action on purpose (docs/specs/tools.md
            // section 3.7); the user made that happen.
            val cancelled = DeviceToolExecutor { _, _ -> throw CancellationException("turn cancelled") }

            val thrown = runCatching { alerting(cancelled).execute("set_timer", JsonNull) }.exceptionOrNull()

            assertTrue(thrown is CancellationException)
            assertTrue(notifier.posted.isEmpty())
        }

    private class Preparing(private val preparation: ToolPreparation) : DeviceToolExecutor {
        override suspend fun execute(
            tool: String,
            arguments: JsonElement,
        ): ToolOutcome = ToolOutcome.Ok(JsonNull)

        override suspend fun prepare(
            tool: String,
            arguments: JsonElement,
        ): ToolPreparation = preparation
    }

    @Test
    fun aRejectedPreparationComesBackUnchangedAndAlertsNothing() =
        runTest {
            // An ambiguous contact is the model's cue to ask a question, not an action that failed.
            val ambiguous = ToolOutcome.Failed("ambiguous", "\"Mom\" fits more than one number.")
            val rejected = ToolPreparation.Rejected(ambiguous)

            val preparation = alerting(Preparing(rejected)).prepare("send_sms", JsonNull)

            assertEquals(rejected, preparation)
            assertTrue(notifier.posted.isEmpty())
        }

    @Test
    fun aReadyPreparationKeepsTheDelegatesResolvedArguments() =
        runTest {
            // Without the forward the default would hand back the unresolved arguments, and a
            // contact name would reach the SMS manager.
            val resolved = buildJsonObject { put("to", "4155550123") }
            val ready = ToolPreparation.Ready(resolved, "Mom (mobile) 4155550123")

            val preparation = alerting(Preparing(ready)).prepare("send_sms", buildJsonObject { put("to", "Mom") })

            assertEquals(ready, preparation)
        }
}
