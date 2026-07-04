// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

/**
 * The per-invocation decision on whether a Shizuku-backed elevated action may run.
 */
sealed interface ElevatedActionDecision {
    /** The Shizuku grant is held; the elevated action may execute. */
    data object Allow : ElevatedActionDecision

    /**
     * The action must not run. Both reasons surface to the orchestrator as a `tool.result`
     * with `status: "unavailable"` (docs/specs/tools.md section 3.6 and Appendix B), which
     * drops the tool to tier two for the rest of the turn.
     *
     * Arguments:
     *     reason: Why the action was blocked.
     */
    data class Block(val reason: ElevatedActionBlockReason) : ElevatedActionDecision
}

/** Why an elevated action was blocked; both map to the wire `unavailable` status. */
enum class ElevatedActionBlockReason {
    /** No Shizuku binder is running, so elevated access is impossible until Shizuku starts. */
    ShizukuUnavailable,

    /** Shizuku is running but the user has not granted the permission; a grant is required. */
    GrantMissing,
}

/**
 * Gates Shizuku-backed elevated actions on the current [ShizukuGrantState] and records every
 * decision for audit (epic #7: elevated actions require explicit grants and every invocation
 * is auditable; docs/specs/tools.md section 6.2).
 *
 * This is the phone's hard local veto from the defense-in-depth model (docs/specs/tools.md
 * section 4.1 and Appendix B): even when the Mac authority believes an elevated tool is
 * enabled, the phone refuses to execute it unless Shizuku is actually
 * [ShizukuGrantState.Granted].
 *
 * Arguments:
 *     auditLog: The sink every authorization decision is written to, allowed or blocked.
 *     clock: Supplies the wall-clock millis stamped on each audit entry; injectable for tests.
 */
class ElevatedActionGate(
    private val auditLog: ElevatedActionAuditLog,
    private val clock: () -> Long = System::currentTimeMillis,
) {
    /**
     * Decides whether one elevated tool invocation may run, and records the decision.
     *
     * Arguments:
     *     tool: The Shizuku-backed tool `name` (see [SHIZUKU_BACKED_TOOLS]).
     *     invocationId: The `tool_calls[].id` this decision correlates to, for audit.
     *     grantState: The live Shizuku grant state from [ShizukuGrantManager].
     *
     * Returns:
     *     [ElevatedActionDecision.Allow] when Shizuku is granted, otherwise
     *     [ElevatedActionDecision.Block] carrying the reason.
     */
    fun authorize(
        tool: String,
        invocationId: String,
        grantState: ShizukuGrantState,
    ): ElevatedActionDecision {
        val decision =
            when (grantState) {
                ShizukuGrantState.Granted -> ElevatedActionDecision.Allow
                ShizukuGrantState.NotGranted ->
                    ElevatedActionDecision.Block(ElevatedActionBlockReason.GrantMissing)
                ShizukuGrantState.Unavailable ->
                    ElevatedActionDecision.Block(ElevatedActionBlockReason.ShizukuUnavailable)
            }
        auditLog.record(
            ElevatedActionAudit(
                invocationId = invocationId,
                tool = tool,
                grantState = grantState,
                decision = decision,
                timestampMillis = clock(),
            ),
        )
        return decision
    }

    companion object {
        /**
         * The v1 tools that can run through Shizuku (docs/specs/tools.md section 6). The
         * caller routes these through the gate; every other tool runs without an elevated
         * grant. `set_location_mode` is listed because it is `backed_by` "Shizuku or
         * `ACCESS_FINE_LOCATION`" (section 6, capability `location`): the caller must gate it
         * here only when the action actually falls back to Shizuku, and take the plain
         * `ACCESS_FINE_LOCATION` path first when that permission is enough (section 6.2). The
         * gate itself is agnostic; it decides on the grant state for whatever tool it is
         * handed.
         */
        val SHIZUKU_BACKED_TOOLS: Set<String> =
            setOf("toggle_setting", "app_control", "set_location_mode")
    }
}
