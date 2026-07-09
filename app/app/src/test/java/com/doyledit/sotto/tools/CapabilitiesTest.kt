// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Unit tests for the capability model (docs/specs/tools.md sections 4.3 and 6): the tool to
 * capability-key mapping, the phone-side `capability_available` rule (including the extra
 * Shizuku gate on elevated tools), and the deterministic `caps.report` snapshot.
 */
class CapabilitiesTest {
    @Test
    fun mapsV1ToolsToTheirCapabilityKeys() {
        assertEquals(Capability.SMS, Capability.forTool("send_sms"))
        assertEquals(Capability.PHONE_CALL, Capability.forTool("place_call"))
        assertEquals(Capability.ALARMS, Capability.forTool("set_timer"))
        assertEquals(Capability.SHIZUKU, Capability.forTool("toggle_setting"))
        assertEquals(Capability.LOCATION, Capability.forTool("set_location_mode"))
        // A Mac-side tool the phone never receives has no phone capability.
        assertEquals(null, Capability.forTool("web_search"))
    }

    @Test
    fun availableRequiresTheGrantedCapability() {
        val snapshot = CapabilitySnapshot(granted = setOf(Capability.SMS), shizuku = false)
        assertTrue(snapshot.available("send_sms"))
        assertFalse(snapshot.available("place_call"))
    }

    @Test
    fun elevatedToolAlsoRequiresTheShizukuFlag() {
        val withoutShizuku = CapabilitySnapshot(granted = setOf(Capability.SHIZUKU), shizuku = false)
        assertFalse(withoutShizuku.available("toggle_setting"))

        val withShizuku = CapabilitySnapshot(granted = setOf(Capability.SHIZUKU), shizuku = true)
        assertTrue(withShizuku.available("toggle_setting"))
    }

    @Test
    fun unknownToolIsNeverAvailable() {
        val snapshot = CapabilitySnapshot(granted = setOf(Capability.SMS), shizuku = true)
        assertFalse(snapshot.available("no_such_tool"))
    }

    @Test
    fun reportSortsTheGrantedKeysDeterministically() {
        val snapshot =
            CapabilitySnapshot(granted = setOf("sms", "alarms", "notifications"), shizuku = true)
        val report = snapshot.toReport(id = "m1", ts = 42.0)

        assertEquals(listOf("alarms", "notifications", "sms"), report.granted)
        assertTrue(report.shizuku)
        assertEquals("m1", report.id)
        assertEquals(42.0, report.ts, 0.0)
    }
}
