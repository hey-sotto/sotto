// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import kotlinx.serialization.json.JsonElement

/**
 * The outcome of running one phone-side tool action, mapped by [ToolInvocationHandler]
 * onto a `tool.result` status (docs/specs/tools.md section 3.6).
 */
sealed interface ToolOutcome {
    /** The action ran; [output] is the JSON returned to the model on an `ok` result. */
    data class Ok(val output: JsonElement) : ToolOutcome

    /** The action failed; maps to `status: error` with this `{code, message}`. */
    data class Failed(val code: String, val message: String) : ToolOutcome

    /**
     * The action could not run because the OS permission or grant is missing; maps to
     * `status: unavailable`, dropping the tool to tier two for the rest of the turn.
     */
    data class Unavailable(val code: String) : ToolOutcome
}

/**
 * What an executor made of an invocation before the owner is asked to confirm it.
 */
sealed interface ToolPreparation {
    /**
     * The call can go ahead.
     *
     * Arguments:
     *     arguments: The arguments to confirm and then execute, with anything the executor
     *         resolved filled in (a contact name replaced by its number).
     *     recipient: Who the action reaches, as the confirmation card should name them, or null
     *         when the tool has no recipient.
     */
    data class Ready(val arguments: JsonElement, val recipient: String? = null) : ToolPreparation

    /**
     * The call cannot go ahead, and the owner is not asked: there is nothing sensible to
     * confirm (an ambiguous or unknown contact).
     *
     * Arguments:
     *     failure: The result to give the model.
     */
    data class Rejected(val failure: ToolOutcome.Failed) : ToolPreparation

    /**
     * The tool's own OS permission is missing now, though the capability snapshot the handler
     * checked said otherwise (a grant revoked since the last report). Refused before the owner
     * is asked to confirm something that cannot run.
     *
     * Arguments:
     *     code: The `unavailable` error code, such as `permission_missing`.
     */
    data class Unavailable(val code: String) : ToolPreparation
}

/**
 * Runs a single phone-side tool as a real device action (native Android API, or the
 * Shizuku bridge for elevated tools). It is invoked only after [ToolInvocationHandler]
 * has cleared the defense-in-depth policy and capability checks and, for a confirming
 * tool, obtained human approval; the executor performs the effect and reports the
 * outcome.
 *
 * The concrete per-tool implementations (send an SMS, place a call, set a timer, toggle a
 * setting through Shizuku) are wired on-device where a real Android runtime exists,
 * mirroring how the transport and voice backends shipped a seam ahead of the native
 * implementation. The handler depends only on this interface, so its full control flow is
 * exercised in plain JVM unit tests with a fake executor.
 */
fun interface DeviceToolExecutor {
    /**
     * Execute [tool] with its already-validated [arguments].
     *
     * Arguments:
     *     tool: The tool `name` to run.
     *     arguments: The parsed, schema-valid arguments from the invocation.
     *
     * Returns:
     *     The [ToolOutcome] to report back to the Mac.
     */
    suspend fun execute(
        tool: String,
        arguments: JsonElement,
    ): ToolOutcome

    /**
     * Resolve what [execute] would act on, before the owner is asked to confirm it, so the
     * confirmation names the real recipient and a call that cannot be resolved is refused
     * without a prompt. The default needs no preparation.
     *
     * Arguments:
     *     tool: The tool `name` about to run.
     *     arguments: The parsed arguments from the invocation.
     *
     * Returns:
     *     The [ToolPreparation]; [execute] receives its arguments when it is [ToolPreparation.Ready].
     */
    suspend fun prepare(
        tool: String,
        arguments: JsonElement,
    ): ToolPreparation = ToolPreparation.Ready(arguments)
}
