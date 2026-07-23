// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.notify

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Unit tests for the alert model (issue #301): the three notification categories the phone
 * raises (proactive, action, error), the slot each one occupies, and the way a reply preview
 * is condensed before it is shown.
 */
class SottoAlertTest {
    @Test
    fun eachSlotIsADistinctNotificationId() {
        val ids = AlertSlot.entries.map { it.notificationId }

        assertEquals("slots must not collide", ids.size, ids.toSet().size)
    }

    @Test
    fun slotsDoNotCollideWithTheForegroundServiceNotifications() {
        // ToolLoopService uses 1001 and WakeWordService 1002; a collision would replace the
        // ongoing link notification with a transient alert.
        val reserved = setOf(1001, 1002)

        assertTrue(AlertSlot.entries.none { it.notificationId in reserved })
    }

    @Test
    fun alertsRideTheChannelThatMatchesTheirCategory() {
        assertEquals(AlertChannel.PROACTIVE, SottoAlert.AssistantReplied("hi").channel)
        assertEquals(AlertChannel.ACTIONS, SottoAlert.ActionNeeded("send_sms", "Text Kate?").channel)
        assertEquals(AlertChannel.ACTIONS, SottoAlert.ActionFailed("send_sms", "no signal").channel)
        assertEquals(AlertChannel.ERRORS, SottoAlert.TurnFailed("the stream dropped").channel)
        assertEquals(AlertChannel.ERRORS, SottoAlert.LinkLost.channel)
    }

    @Test
    fun anActionNeedingAConfirmationIsTheOnlyHighImportanceChannel() {
        // A waiting confirmation expires on the phone's 120 s budget, so it is the one alert
        // that has to interrupt; everything else stays quiet in the shade.
        assertEquals(AlertImportance.HIGH, AlertChannel.ACTIONS.importance)
        assertFalse(AlertChannel.PROACTIVE.importance == AlertImportance.HIGH)
        assertFalse(AlertChannel.ERRORS.importance == AlertImportance.HIGH)
    }

    @Test
    fun onlyTheAlertsWithASourceThatResolvesThemAreStanding() {
        // A standing alert is deferred past a trip to the foreground, so it must be one whose
        // condition someone later ends; a transient one would otherwise never go away.
        assertTrue(SottoAlert.ActionNeeded("send_sms", "Text Kate?").standing)
        assertTrue(SottoAlert.LinkLost.standing)
        assertFalse(SottoAlert.AssistantReplied("hi").standing)
        assertFalse(SottoAlert.TurnFailed("the stream dropped").standing)
        assertFalse(SottoAlert.ActionFailed("send_sms", "no signal").standing)
    }

    @Test
    fun aReplyPreviewIsCollapsedOntoOneLine() {
        val alert = SottoAlert.AssistantReplied("The first line.\n\n  The second   line.")

        assertEquals("The first line. The second line.", alert.body)
    }

    @Test
    fun aLongReplyPreviewIsTruncated() {
        val alert = SottoAlert.AssistantReplied("x".repeat(SottoAlert.PREVIEW_LIMIT + 50))

        assertEquals(SottoAlert.PREVIEW_LIMIT + 1, alert.body.length)
        assertTrue(alert.body.endsWith("…"))
    }

    @Test
    fun aFailedActionNamesTheToolAndTheReason() {
        val alert = SottoAlert.ActionFailed("send_sms", "The message could not be sent.")

        assertTrue(alert.body.contains("send_sms"))
        assertTrue(alert.body.contains("The message could not be sent."))
    }
}
