// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import com.doyledit.sotto.tools.control.Ulid
import kotlinx.serialization.json.JsonElement

/**
 * Runs a covered tool for the phone's own fast path: the same precheck, `prepare` and guarded
 * `execute` a Mac `tool.invoke` gets in [ToolInvocationHandler], over the same executors, with no
 * control stream and no confirmation (a covered tool is low risk and never confirmed; the gate
 * that decides whether to run one is [FastPathToolGate]). There is no second device path.
 *
 * Arguments:
 *     availability: The owner's per-tool switch and the live capability snapshot.
 *     executor: The device executors, wrapped so a failed action raises its alert.
 *     elevated: The Shizuku grant veto for elevated tools.
 */
class LocalToolRunner(
    availability: ToolAvailability,
    executor: DeviceToolExecutor,
    elevated: ElevatedActionAuthorizer,
) {
    private val guard = GuardedToolExecution(availability, executor, elevated)

    /** Whether [tool] is available and its executor accepts [arguments] (`prepare` returned Ready). */
    suspend fun prepare(
        tool: String,
        arguments: JsonElement,
    ): Boolean = guard.precheck(tool) == null && guard.prepare(tool, arguments) is ToolPreparation.Ready

    /**
     * Run [tool] once. A tool that became unavailable since the check answers `Unavailable` with the
     * handler's own code; the executor is never reached.
     */
    suspend fun run(
        tool: String,
        arguments: JsonElement,
    ): ToolOutcome {
        guard.precheck(tool)?.let { return it.toOutcome() }
        return guard.execute(tool, Ulid.next(), arguments)
    }

    private fun Evaluated.toOutcome(): ToolOutcome = ToolOutcome.Unavailable(error?.code ?: "unavailable")
}
