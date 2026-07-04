// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update

/**
 * One audit record for an elevated-action authorization (epic #7: every invocation is
 * auditable). Captures what was attempted, the grant state at the time, the decision, and
 * when, so an approved or refused elevated action stays accountable after the fact.
 *
 * Arguments:
 *     invocationId: The `tool_calls[].id` the decision correlates to.
 *     tool: The Shizuku-backed tool name.
 *     grantState: The Shizuku grant state when the decision was made.
 *     decision: Whether the action was allowed or blocked.
 *     timestampMillis: Wall-clock time of the decision, in epoch millis.
 */
data class ElevatedActionAudit(
    val invocationId: String,
    val tool: String,
    val grantState: ShizukuGrantState,
    val decision: ElevatedActionDecision,
    val timestampMillis: Long,
)

/**
 * The sink for [ElevatedActionAudit] records. Kept behind an interface so the trail can move
 * to durable storage later without touching the gate; the in-process
 * [InMemoryElevatedActionAuditLog] backs the current build and the unit tests.
 */
interface ElevatedActionAuditLog {
    /** The append-only trail, oldest first. */
    val entries: StateFlow<List<ElevatedActionAudit>>

    /**
     * Appends one decision to the trail.
     *
     * Arguments:
     *     entry: The audit record to retain.
     */
    fun record(entry: ElevatedActionAudit)
}

/** An [ElevatedActionAuditLog] that retains records in process for the app's lifetime. */
class InMemoryElevatedActionAuditLog : ElevatedActionAuditLog {
    private val backing = MutableStateFlow<List<ElevatedActionAudit>>(emptyList())

    override val entries: StateFlow<List<ElevatedActionAudit>> = backing.asStateFlow()

    override fun record(entry: ElevatedActionAudit) {
        backing.update { it + entry }
    }
}
