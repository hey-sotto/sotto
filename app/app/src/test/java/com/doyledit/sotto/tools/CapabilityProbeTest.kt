// SPDX-License-Identifier: AGPL-3.0-only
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
        assistant: Boolean = true,
    ) = CapabilityProbe(
        permissions = { it in permissions },
        notifications = FakeNotifications(notifications),
        shizuku = { shizuku },
        holdsAssistant = { assistant },
    )

    @Test
    fun smsIsReportedOnlyWhileSottoHoldsTheAssistantRole() {
        val permission = setOf(SmsToolExecutor.SEND_SMS_PERMISSION, RecipientResolver.READ_CONTACTS_PERMISSION)

        val held = probe(permissions = permission, assistant = true).snapshot()
        val lost = probe(permissions = permission, assistant = false).snapshot()

        assertTrue(Capability.SMS in held.granted)
        assertFalse("the Mac must stop offering send_sms", Capability.SMS in lost.granted)
        // The role gates texting only.
        assertTrue(Capability.CONTACTS in lost.granted)
    }

    @Test
    fun aMissingCallPermissionIsReportedRequestableAndNotGranted() {
        val snapshot = probe().snapshot()

        assertFalse(Capability.PHONE_CALL in snapshot.granted)
        assertEquals(setOf(Capability.PHONE_CALL), snapshot.requestable)
    }

    @Test
    fun aHeldCallPermissionIsGrantedAndNoLongerRequestable() {
        val snapshot = probe(permissions = setOf(PlaceCallToolExecutor.CALL_PHONE_PERMISSION)).snapshot()

        assertTrue(Capability.PHONE_CALL in snapshot.granted)
        assertTrue(snapshot.requestable.isEmpty())
    }

    @Test
    fun smsIsNeverRequestableWithOrWithoutTheRole() {
        assertFalse(Capability.SMS in probe(assistant = true).snapshot().requestable)
        assertFalse(Capability.SMS in probe(assistant = false).snapshot().requestable)
    }

    @Test
    fun aRequestableCapabilityMakesItsToolCallableButNotAvailable() {
        val snapshot = probe().snapshot()

        assertFalse(snapshot.available("place_call"))
        assertTrue(snapshot.callableOrRequestable("place_call"))
        assertFalse(snapshot.callableOrRequestable("send_sms"))
    }

    @Test
    fun theReportCarriesTheRequestableKeysSorted() {
        val report = CapabilitySnapshot(setOf("sms"), false, requestable = setOf("phone_call")).toReport("m", 1.0)

        assertEquals(listOf("phone_call"), report.requestable)
        assertEquals(listOf("sms"), report.granted)
    }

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

        // `contacts` backs no tool of its own; it tells the Mac a name can be resolved here.
        assertEquals(Capability.TOOL_CAPABILITY.values.toSet() + Capability.CONTACTS, everything.granted)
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
    fun contactsIsReportedOnceReadContactsIsGranted() {
        assertFalse(Capability.CONTACTS in probe().snapshot().granted)
        val onlyContacts = probe(permissions = setOf(RecipientResolver.READ_CONTACTS_PERMISSION)).snapshot()
        assertTrue(Capability.CONTACTS in onlyContacts.granted)
        // Contacts gates no tool: holding it alone does not make texting or calling available...
        assertFalse(onlyContacts.available("send_sms"))
        assertFalse(onlyContacts.available("place_call"))
        // ...and lacking it does not stop them, since a number still texts and calls.
        val withoutContacts =
            probe(
                permissions = setOf(SmsToolExecutor.SEND_SMS_PERMISSION, PlaceCallToolExecutor.CALL_PHONE_PERMISSION),
            ).snapshot()
        assertFalse(Capability.CONTACTS in withoutContacts.granted)
        assertTrue(withoutContacts.available("send_sms"))
        assertTrue(withoutContacts.available("place_call"))
    }

    @Test
    fun runtimePermissionsForCapabilityMapsAKeyToTheGrantsTheToolsScreenMustRequest() {
        val contacts = RecipientResolver.READ_CONTACTS_PERMISSION
        // Texting and calling also ask for contacts, so "text Mom" can find Mom.
        assertEquals(
            listOf(SmsToolExecutor.SEND_SMS_PERMISSION, contacts),
            CapabilityProbe.runtimePermissionsForCapability("sms"),
        )
        assertEquals(
            listOf(PlaceCallToolExecutor.CALL_PHONE_PERMISSION, contacts),
            CapabilityProbe.runtimePermissionsForCapability("phone_call"),
        )
        assertEquals(
            listOf(CalendarToolExecutor.READ_CALENDAR_PERMISSION),
            CapabilityProbe.runtimePermissionsForCapability("calendar_read"),
        )
        assertEquals(
            listOf(CalendarToolExecutor.WRITE_CALENDAR_PERMISSION),
            CapabilityProbe.runtimePermissionsForCapability("calendar_write"),
        )
        // Keys with no requestable runtime permission: the ungated ones, the notification
        // listener (a settings-screen special access), Shizuku, and a Mac-side tool (null).
        assertEquals(emptyList<String>(), CapabilityProbe.runtimePermissionsForCapability("alarms"))
        assertEquals(emptyList<String>(), CapabilityProbe.runtimePermissionsForCapability("notifications"))
        assertEquals(emptyList<String>(), CapabilityProbe.runtimePermissionsForCapability("shizuku"))
        assertEquals(emptyList<String>(), CapabilityProbe.runtimePermissionsForCapability("no_such_capability"))
        assertEquals(emptyList<String>(), CapabilityProbe.runtimePermissionsForCapability(null))
    }
}
