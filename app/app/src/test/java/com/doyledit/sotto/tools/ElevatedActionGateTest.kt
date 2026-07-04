// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Unit tests for [ElevatedActionGate], the phone's hard local veto over Shizuku-backed
 * elevated actions (docs/specs/tools.md sections 4.1, 6.2, and Appendix B). The action runs
 * only when Shizuku is granted; otherwise it is blocked with a reason that maps to the wire
 * `unavailable` status, and every decision, allowed or blocked, is written to the audit log.
 */
class ElevatedActionGateTest {
    private fun gate(
        auditLog: ElevatedActionAuditLog,
        now: Long = 1_751_130_000_000L,
    ) = ElevatedActionGate(auditLog) { now }

    @Test
    fun allowsWhenShizukuIsGranted() {
        val decision =
            gate(InMemoryElevatedActionAuditLog())
                .authorize("toggle_setting", "call_a", ShizukuGrantState.Granted)

        assertEquals(ElevatedActionDecision.Allow, decision)
    }

    @Test
    fun blocksWithGrantMissingWhenNotGranted() {
        val decision =
            gate(InMemoryElevatedActionAuditLog())
                .authorize("app_control", "call_b", ShizukuGrantState.NotGranted)

        assertEquals(
            ElevatedActionDecision.Block(ElevatedActionBlockReason.GrantMissing),
            decision,
        )
    }

    @Test
    fun blocksWithUnavailableWhenBinderAbsent() {
        val decision =
            gate(InMemoryElevatedActionAuditLog())
                .authorize("set_location_mode", "call_c", ShizukuGrantState.Unavailable)

        assertEquals(
            ElevatedActionDecision.Block(ElevatedActionBlockReason.ShizukuUnavailable),
            decision,
        )
    }

    @Test
    fun recordsEveryDecisionForAudit() {
        val audit = InMemoryElevatedActionAuditLog()
        val gate = gate(audit, now = 42L)

        gate.authorize("toggle_setting", "call_a", ShizukuGrantState.Granted)
        gate.authorize("app_control", "call_b", ShizukuGrantState.NotGranted)

        val entries = audit.entries.value
        assertEquals(2, entries.size)
        assertEquals(
            ElevatedActionAudit(
                invocationId = "call_a",
                tool = "toggle_setting",
                grantState = ShizukuGrantState.Granted,
                decision = ElevatedActionDecision.Allow,
                timestampMillis = 42L,
            ),
            entries[0],
        )
        assertEquals("call_b", entries[1].invocationId)
        assertEquals(
            ElevatedActionDecision.Block(ElevatedActionBlockReason.GrantMissing),
            entries[1].decision,
        )
    }

    @Test
    fun listsTheV1ShizukuBackedTools() {
        assertEquals(
            setOf("toggle_setting", "app_control", "set_location_mode"),
            ElevatedActionGate.SHIZUKU_BACKED_TOOLS,
        )
        assertTrue("toggle_setting" in ElevatedActionGate.SHIZUKU_BACKED_TOOLS)
    }
}
