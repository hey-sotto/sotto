// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import com.doyledit.sotto.diagnostics.FastPathStep
import com.doyledit.sotto.sync.MirrorSnapshot
import com.doyledit.sotto.sync.SyncEntity
import com.doyledit.sotto.sync.SyncScope
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull

/**
 * The tool half of the fast path's preconditions: may the phone run this tool without the Mac?
 * It never grants anything the Mac turn would not: the same [ToolAvailability] the handler's
 * precheck reads, plus the checks the handler leaves to the Mac (a stored `confirm: always`, a
 * high-risk tool, a synced `tool_toggle` row the phone's own store does not apply).
 *
 * Arguments:
 *     availability: The owner's per-tool switch and the live capability snapshot.
 *     confirmOf: The stored `confirm` value for a tool in the policy store (`default` when none).
 *     mirror: The phone's sync mirror, read for `tool_toggle` rows at global and project scope.
 */
class FastPathToolGate(
    private val availability: ToolAvailability,
    private val confirmOf: (String) -> String,
    private val mirror: () -> MirrorSnapshot,
) {
    /**
     * The first reason [tool] must go to the Mac, or null when the phone may run it.
     *
     * Arguments:
     *     tool: The tool the matcher chose.
     *     projectId: The conversation's resolved project (its own, else the default project).
     */
    fun block(
        tool: String,
        projectId: String?,
    ): FastPathStep? =
        when {
            !availability.isEnabled(tool) -> FastPathStep.TOOL_OFF
            confirmOf(tool) == CONFIRM_ALWAYS -> FastPathStep.CONFIRM_ALWAYS
            !availability.snapshot().available(tool) -> FastPathStep.CAPABILITY
            tool in ToolInvocationHandler.LOCALLY_HIGH_RISK_TOOLS -> FastPathStep.HIGH_RISK
            syncedRowBlocks(tool, projectId) -> FastPathStep.SYNCED_TOGGLE
            else -> null
        }

    private fun syncedRowBlocks(
        tool: String,
        projectId: String?,
    ): Boolean {
        val scopes = setOfNotNull(SyncScope.GLOBAL, projectId)
        return mirror().live(SyncEntity.ToolToggle).any { change ->
            val fields = change.fields ?: return@any false
            val rowTool = (fields["tool_id"] as? JsonPrimitive)?.takeIf { it.isString }?.content
            val scope = (fields["scope"] as? JsonPrimitive)?.takeIf { it.isString }?.content
            val enabled = (fields["enabled"] as? JsonPrimitive)?.booleanOrNull
            val confirm = (fields["confirm"] as? JsonPrimitive)?.takeIf { it.isString }?.content
            rowTool == tool && scope in scopes && (enabled == false || confirm == CONFIRM_ALWAYS)
        }
    }

    private companion object {
        const val CONFIRM_ALWAYS = "always"
    }
}
