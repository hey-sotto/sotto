// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import kotlinx.serialization.json.JsonElement

/**
 * A [DeviceToolExecutor] that dispatches to a per-tool executor registry (docs/specs/tools.md
 * section 3.2). Each concrete on-device action (send an SMS, set a timer, toggle a setting)
 * registers under its tool `name`; a tool with no registered executor resolves to
 * [ToolOutcome.Unavailable] with [NO_EXECUTOR], which [ToolInvocationHandler] maps to a
 * `tool.result` of `status: unavailable`, dropping the tool to tier two for the rest of the
 * turn rather than crashing the loop.
 *
 * The registry starts empty on the phone: the sibling tool-loop issues register the real
 * executors, and until then every phone-side tool call cleanly reports `unavailable`.
 *
 * Arguments:
 *     executors: The tool `name` to [DeviceToolExecutor] map; empty by default.
 */
class DeviceToolExecutorRegistry(
    private val executors: Map<String, DeviceToolExecutor> = emptyMap(),
) : DeviceToolExecutor {
    override suspend fun execute(
        tool: String,
        arguments: JsonElement,
    ): ToolOutcome {
        val executor = executors[tool] ?: return ToolOutcome.Unavailable(NO_EXECUTOR)
        return executor.execute(tool, arguments)
    }

    override suspend fun prepare(
        tool: String,
        arguments: JsonElement,
    ): ToolPreparation = executors[tool]?.prepare(tool, arguments) ?: ToolPreparation.Ready(arguments)

    companion object {
        /** The `unavailable` error code reported when no on-device executor is registered. */
        const val NO_EXECUTOR: String = "no_executor"
    }
}
