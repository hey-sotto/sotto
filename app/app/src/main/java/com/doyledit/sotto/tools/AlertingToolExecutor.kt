// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import com.doyledit.sotto.notify.AlertSink
import com.doyledit.sotto.notify.SottoAlert
import kotlinx.coroutines.CancellationException
import kotlinx.serialization.json.JsonElement

/**
 * Wraps a [DeviceToolExecutor] and tells the user when an action they asked for did not happen
 * (issue #301). The Mac words the failure into its reply, which is no help to someone who asked
 * by voice and walked away, or whose phone is in a pocket; a notification is the only thing that
 * reaches them.
 *
 * A decorator rather than a branch inside [ToolInvocationHandler], because the executor seam is
 * exactly the point where "the action ran and failed" is distinguishable from every other
 * terminal the handler produces. Denied, timed out, and unavailable invocations never reach an
 * executor: the first two are the user's own decision (or non-decision), and the third is a
 * standing configuration answer, so none of them is news.
 *
 * Arguments:
 *     delegate: The executor that performs the real device action.
 *     alerts: Where the failure notification goes.
 */
class AlertingToolExecutor(
    private val delegate: DeviceToolExecutor,
    private val alerts: AlertSink,
) : DeviceToolExecutor {
    override suspend fun execute(
        tool: String,
        arguments: JsonElement,
    ): ToolOutcome {
        val result = runCatching { delegate.execute(tool, arguments) }
        result.exceptionOrNull()?.let { failure ->
            // A cancellation is a barge-in or a turn.cancel, which the user caused; a non-Exception
            // Error is unrecoverable. Neither is a failed action, and both must keep propagating so
            // the handler's own mapping is unchanged.
            if (failure is CancellationException || failure !is Exception) throw failure
            alerts.raise(SottoAlert.ActionFailed(tool, failure.message ?: ACTION_FAILED))
            throw failure
        }
        val outcome = result.getOrThrow()
        if (outcome is ToolOutcome.Failed) alerts.raise(SottoAlert.ActionFailed(tool, outcome.message))
        return outcome
    }

    // Forwarded untouched and without an alert: a refusal before the owner is asked (an ambiguous
    // contact) is the model's cue to ask a question, not an action that failed.
    override suspend fun prepare(
        tool: String,
        arguments: JsonElement,
    ): ToolPreparation = delegate.prepare(tool, arguments)

    private companion object {
        /** What an executor that threw without a message is reported as. */
        const val ACTION_FAILED = "The action failed."
    }
}
