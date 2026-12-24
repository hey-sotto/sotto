// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import kotlinx.coroutines.CancellationException
import kotlinx.serialization.json.JsonElement

/**
 * The guard around a device tool, shared by the Mac-driven [ToolInvocationHandler] and the
 * phone's own [LocalToolRunner] so the two cannot drift: the owner's switch and the live
 * capability are checked first, a throwing executor becomes a failed result, and a Shizuku-backed
 * tool goes through the elevated-action gate before it runs.
 *
 * Arguments:
 *     availability: The owner's per-tool switch and the live capability snapshot.
 *     executor: The device executors (production wraps them in [AlertingToolExecutor]).
 *     elevated: The Shizuku grant veto for elevated tools.
 */
internal class GuardedToolExecution(
    private val availability: ToolAvailability,
    private val executor: DeviceToolExecutor,
    private val elevated: ElevatedActionAuthorizer,
) {
    /**
     * The `unavailable` result for a tool the owner switched off or whose capability is missing, else
     * null. A requestable capability passes: the executor asks the owner once the call is resolved.
     */
    fun precheck(tool: String): Evaluated? =
        when {
            !availability.isEnabled(tool) ->
                Evaluated.unavailable("not_enabled", "The tool is not enabled on this device.")
            !availability.snapshot().callableOrRequestable(tool) ->
                Evaluated.unavailable("permission_missing", "The required permission is not granted.")
            else -> null
        }

    /**
     * Run [DeviceToolExecutor.prepare], turning a thrown exception into the same `execution_failed`
     * result a throwing [DeviceToolExecutor.execute] gets.
     */
    suspend fun prepare(
        tool: String,
        arguments: JsonElement,
    ): ToolPreparation =
        runCatching { executor.prepare(tool, arguments) }
            .getOrElse { failure ->
                if (failure is CancellationException || failure !is Exception) throw failure
                ToolPreparation.Rejected(
                    ToolOutcome.Failed("execution_failed", failure.message ?: "The tool action failed."),
                )
            }

    /** Run [tool] once, past the elevated gate, mapping a thrown exception to a failed outcome. */
    suspend fun execute(
        tool: String,
        invocationId: String,
        arguments: JsonElement,
    ): ToolOutcome {
        if (tool in ElevatedActionGate.SHIZUKU_BACKED_TOOLS) {
            val decision = elevated.authorize(tool, invocationId)
            if (decision is ElevatedActionDecision.Block) return decision.reason.toUnavailable()
        }
        return runCatching { executor.execute(tool, arguments) }
            .getOrElse { failure ->
                if (failure is CancellationException) throw failure
                // A non-Exception Throwable (an Error, e.g. OOM) is unrecoverable; propagate it
                // rather than masking it as a Failed tool result. Only genuine Exceptions map to a
                // terminal error result the Mac can act on.
                if (failure !is Exception) throw failure
                ToolOutcome.Failed("execution_failed", failure.message ?: "The tool action failed.")
            }
    }
}
