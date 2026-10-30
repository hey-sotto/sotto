// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Unit tests for [CapabilityProbe], the live source of the phone's granted capabilities
 * (docs/specs/tools.md sections 4.3 and 6). They drive the probe against fake permission,
 * notification-listener, and Shizuku seams, asserting the capability-key mapping for each
 * backing grant and that a probed snapshot is what turns an enabled tool callable.
 */
class CapabilityProbeTest {
    private class FakeNotifications(private val enabled: Boolean) : NotificationAccess {
        override fun isEnabled(): Boolean = enabled

        override fun active(): List<NotificationSummary> = emptyList()
    }

    private fun probe(
        permissions: Set<String> = emptySet(),
        notifications: Boolean = false,
        shizuku: Boolean = false,
    ) = CapabilityProbe(
        permissions = { it in permissions },
        notifications = FakeNotifications(notifications),
        shizuku = { shizuku },
    )

    @Test
    fun freshInstallReportsOnlyTheCapabilitiesNoGrantGates() {
        val snapshot = probe().snapshot()

        assertEquals(CapabilityProbe.UNGATED_CAPABILITIES, snapshot.granted)
        assertFalse(snapshot.shizuku)
        // The permission-gated keys stay out until their grant lands.
        assertFalse(Capability.SMS in snapshot.granted)
        assertFalse(Capability.NOTIFICATIONS in snapshot.granted)
        assertFalse(Capability.LOCATION in snapshot.granted)
    }

    @Test
    fun eachRuntimePermissionBacksItsCapabilityKey() {
        val sms = probe(permissions = setOf(SmsToolExecutor.SEND_SMS_PERMISSION)).snapshot()
        assertTrue(Capability.SMS in sms.granted)
        assertFalse(Capability.PHONE_CALL in sms.granted)

        val call = probe(permissions = setOf(PlaceCallToolExecutor.CALL_PHONE_PERMISSION)).snapshot()
        assertTrue(Capability.PHONE_CALL in call.granted)

        val read = probe(permissions = setOf(CalendarToolExecutor.READ_CALENDAR_PERMISSION)).snapshot()
        assertTrue(Capability.CALENDAR_READ in read.granted)
        // Reading the calendar never implies writing it.
        assertFalse(Capability.CALENDAR_WRITE in read.granted)

        val write = probe(permissions = setOf(CalendarToolExecutor.WRITE_CALENDAR_PERMISSION)).snapshot()
        assertTrue(Capability.CALENDAR_WRITE in write.granted)
    }

    @Test
    fun notificationListenerBindingBacksTheNotificationsCapability() {
        assertTrue(Capability.NOTIFICATIONS in probe(notifications = true).snapshot().granted)
        assertFalse(Capability.NOTIFICATIONS in probe(notifications = false).snapshot().granted)
    }

    @Test
    fun shizukuGrantBacksBothTheFlagAndTheCapabilityKey() {
        val snapshot = probe(shizuku = true).snapshot()

        assertTrue(snapshot.shizuku)
        assertTrue(Capability.SHIZUKU in snapshot.granted)
    }

    @Test
    fun locationIsBackedByShizukuOnly() {
        // tools.md section 6 backs set_location_mode with "Shizuku or ACCESS_FINE_LOCATION", but
        // this phone can only hold the Shizuku one: the app declares no location permission, and
        // available() Shizuku-gates the tool anyway, so reporting the key off a location grant
        // would advertise a tool the phone then vetoes on every call.
        assertTrue(Capability.LOCATION in probe(shizuku = true).snapshot().granted)
        assertFalse(Capability.LOCATION in probe().snapshot().granted)
    }

    @Test
    fun everyV1CapabilityKeyIsProbed() {
        // No capability key may fall through the probe unreported: a key the probe never emits
        // would gate its tool `unavailable` forever (the empty-snapshot bug this closes).
        val everyPermission = CapabilityProbe.CAPABILITY_PERMISSIONS.values.toSet()
        val everything = probe(permissions = everyPermission, notifications = true, shizuku = true).snapshot()

        assertEquals(Capability.TOOL_CAPABILITY.values.toSet(), everything.granted)
    }

    @Test
    fun aGrantedCapabilityMakesItsToolAvailable() {
        // The end of the gate: an enabled tool whose permission is granted passes available().
        val withSms = probe(permissions = setOf(SmsToolExecutor.SEND_SMS_PERMISSION)).snapshot()
        assertTrue(withSms.available("send_sms"))

        val withoutSms = probe().snapshot()
        assertFalse(withoutSms.available("send_sms"))
        // A capability with no grant gate is available as soon as the tool is enabled.
        assertTrue(withoutSms.available("set_timer"))
    }

    @Test
    fun runtimePermissionForCapabilityMapsAKeyToTheGrantTheToolsScreenMustRequest() {
        assertEquals(SmsToolExecutor.SEND_SMS_PERMISSION, CapabilityProbe.runtimePermissionForCapability("sms"))
        assertEquals(
            PlaceCallToolExecutor.CALL_PHONE_PERMISSION,
            CapabilityProbe.runtimePermissionForCapability("phone_call"),
        )
        assertEquals(
            CalendarToolExecutor.READ_CALENDAR_PERMISSION,
            CapabilityProbe.runtimePermissionForCapability("calendar_read"),
        )
        assertEquals(
            CalendarToolExecutor.WRITE_CALENDAR_PERMISSION,
            CapabilityProbe.runtimePermissionForCapability("calendar_write"),
        )
        // Keys with no requestable runtime permission: the ungated ones, the notification
        // listener (a settings-screen special access), Shizuku, and a Mac-side tool (null).
        assertEquals(null, CapabilityProbe.runtimePermissionForCapability("alarms"))
        assertEquals(null, CapabilityProbe.runtimePermissionForCapability("notifications"))
        assertEquals(null, CapabilityProbe.runtimePermissionForCapability("shizuku"))
        assertEquals(null, CapabilityProbe.runtimePermissionForCapability("no_such_capability"))
        assertEquals(null, CapabilityProbe.runtimePermissionForCapability(null))
    }
}
