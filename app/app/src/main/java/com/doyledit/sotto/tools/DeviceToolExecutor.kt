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
}
