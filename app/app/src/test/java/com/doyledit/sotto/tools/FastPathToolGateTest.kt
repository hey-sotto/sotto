// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import com.doyledit.sotto.diagnostics.FastPathStep
import com.doyledit.sotto.sync.MirrorSnapshot
import com.doyledit.sotto.sync.MirroredRecord
import com.doyledit.sotto.sync.SyncChange
import com.doyledit.sotto.sync.SyncEntity
import com.doyledit.sotto.sync.SyncOp
import com.doyledit.sotto.sync.SyncScope
import com.doyledit.sotto.sync.toolToggleId
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** The tool half of the fast path's preconditions, one decline per cause. */
class FastPathToolGateTest {
    private var enabled = true
    private var granted = true
    private var confirm = "default"
    private var mirror = MirrorSnapshot()

    private val gate =
        FastPathToolGate(
            availability =
                object : ToolAvailability {
                    override fun isEnabled(tool: String) = enabled

                    override fun snapshot() =
                        CapabilitySnapshot(
                            if (granted) {
                                setOfNotNull(Capability.forTool("set_timer"), Capability.forTool("send_sms"))
                            } else {
                                emptySet()
                            },
                            shizuku = false,
                        )
                },
            confirmOf = { confirm },
            mirror = { mirror },
        )

    private fun toggle(
        scope: String,
        tool: String = "set_timer",
        enabled: Boolean = true,
        confirm: String = "default",
        op: SyncOp = SyncOp.Upsert,
    ): MirroredRecord {
        val id = toolToggleId(scope, tool)
        val change =
            SyncChange(
                SyncEntity.ToolToggle,
                id,
                op,
                updatedAt = 1L,
                updatedBy = "mac",
                fields =
                    JsonObject(
                        mapOf(
                            "tool_id" to JsonPrimitive(tool),
                            "scope" to JsonPrimitive(scope),
                            "enabled" to JsonPrimitive(enabled),
                            "confirm" to JsonPrimitive(confirm),
                        ),
                    ),
            )
        return MirroredRecord(change)
    }

    private fun mirrored(vararg records: MirroredRecord) {
        mirror = MirrorSnapshot(records = records.associateBy { it.change.id })
    }

    @Test
    fun an_enabled_granted_ordinary_tool_is_allowed() = assertNull(gate.block("set_timer", "p-default"))

    @Test
    fun a_tool_switched_off_in_the_policy_store_declines() {
        enabled = false

        assertEquals(FastPathStep.TOOL_OFF, gate.block("set_timer", null))
    }

    @Test
    fun a_stored_confirm_of_always_declines() {
        confirm = "always"

        assertEquals(FastPathStep.CONFIRM_ALWAYS, gate.block("set_timer", null))
    }

    @Test
    fun a_capability_that_is_not_granted_declines() {
        granted = false

        assertEquals(FastPathStep.CAPABILITY, gate.block("set_timer", null))
    }

    @Test
    fun a_locally_high_risk_tool_declines_even_when_enabled_and_granted() =
        assertEquals(FastPathStep.HIGH_RISK, gate.block("send_sms", null))

    @Test
    fun a_global_synced_off_row_declines() {
        mirrored(toggle(SyncScope.GLOBAL, enabled = false))

        assertEquals(FastPathStep.SYNCED_TOGGLE, gate.block("set_timer", null))
    }

    @Test
    fun a_global_synced_confirm_always_row_declines() {
        mirrored(toggle(SyncScope.GLOBAL, confirm = "always"))

        assertEquals(FastPathStep.SYNCED_TOGGLE, gate.block("set_timer", null))
    }

    @Test
    fun the_resolved_projects_row_declines_including_the_default_projects_own() {
        mirrored(toggle("p-default", enabled = false))

        assertEquals(FastPathStep.SYNCED_TOGGLE, gate.block("set_timer", "p-default"))
    }

    @Test
    fun a_row_for_another_project_another_tool_or_a_delete_does_not_decline() {
        mirrored(
            toggle("p-work", enabled = false),
            toggle(SyncScope.GLOBAL, tool = "get_battery", enabled = false),
            toggle(SyncScope.GLOBAL, enabled = false, op = SyncOp.Delete),
        )

        assertNull(gate.block("set_timer", "p-default"))
    }
}
