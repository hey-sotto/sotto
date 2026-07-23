// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.notify

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Unit tests for [AlertCenter], the policy layer between the app's alert sources and the
 * system tray (issue #301): foreground suppression, per-slot de-duplication, replacement of a
 * stale alert in the same slot, and the clear-on-open rule.
 */
class AlertCenterTest {
    private val notifier = RecordingNotifier()
    private val center = AlertCenter(notifier)

    @Test
    fun raisingAnAlertWhileBackgroundedPostsIt() {
        center.raise(SottoAlert.LinkLost)

        assertEquals(listOf<SottoAlert>(SottoAlert.LinkLost), notifier.posted)
    }

    @Test
    fun theSameAlertIsPostedOnlyOnce() {
        center.raise(SottoAlert.LinkLost)
        center.raise(SottoAlert.LinkLost)
        center.raise(SottoAlert.LinkLost)

        assertEquals("a repeated alert must not re-buzz the phone", 1, notifier.posted.size)
    }

    @Test
    fun aChangedAlertInTheSameSlotReplacesTheShowingOne() {
        center.raise(SottoAlert.TurnFailed("the stream dropped"))
        center.raise(SottoAlert.TurnFailed("the Mac is unreachable"))

        assertEquals(2, notifier.posted.size)
        assertEquals(SottoAlert.TurnFailed("the Mac is unreachable"), notifier.posted.last())
    }

    @Test
    fun anAlertRaisedWhileTheAppIsOnScreenIsSuppressed() {
        center.onVisibilityChanged(foreground = true)

        center.raise(SottoAlert.TurnFailed("the stream dropped"))

        assertTrue("the screen already says this", notifier.posted.isEmpty())
    }

    @Test
    fun aStandingAlertSuppressedInTheForegroundIsPostedWhenTheAppLeavesTheScreen() {
        // The confirmation asked for in the app and then pocketed: the 120 s budget is still
        // running, and the card is now invisible.
        center.onVisibilityChanged(foreground = true)
        center.raise(SottoAlert.ActionNeeded("send_sms", "Text Kate?"))

        center.onVisibilityChanged(foreground = false)

        assertEquals(SottoAlert.ActionNeeded("send_sms", "Text Kate?"), notifier.posted.single())
    }

    @Test
    fun aTransientAlertSuppressedInTheForegroundIsForgotten() {
        // The user was looking at the error line when it happened; raising it later would be
        // telling them about a moment that has passed.
        center.onVisibilityChanged(foreground = true)
        center.raise(SottoAlert.TurnFailed("the stream dropped"))

        center.onVisibilityChanged(foreground = false)

        assertTrue(notifier.posted.isEmpty())
    }

    @Test
    fun aStandingAlertResolvedInTheForegroundIsNotPostedOnTheWayOut() {
        center.onVisibilityChanged(foreground = true)
        center.raise(SottoAlert.LinkLost)
        center.resolve(AlertSlot.LINK_LOST)

        center.onVisibilityChanged(foreground = false)

        assertTrue("the link came back while the user was here", notifier.posted.isEmpty())
    }

    @Test
    fun leavingTheScreenWithNothingStandingPostsNothing() {
        center.onVisibilityChanged(foreground = true)

        center.onVisibilityChanged(foreground = false)

        assertTrue(notifier.posted.isEmpty())
    }

    @Test
    fun resolvingASlotClearsIt() {
        center.raise(SottoAlert.LinkLost)
        center.resolve(AlertSlot.LINK_LOST)

        assertEquals(listOf(AlertSlot.LINK_LOST), notifier.cleared)
    }

    @Test
    fun resolvingASlotClearsItEvenWithNothingRecorded() {
        // Notifications outlive the process, so a slot posted before a restart has to be
        // clearable by a center that never posted it.
        center.resolve(AlertSlot.LINK_LOST)

        assertEquals(listOf(AlertSlot.LINK_LOST), notifier.cleared)
    }

    @Test
    fun anAlertRaisedAgainAfterBeingResolvedIsPostedAgain() {
        center.raise(SottoAlert.LinkLost)
        center.resolve(AlertSlot.LINK_LOST)
        center.raise(SottoAlert.LinkLost)

        assertEquals(2, notifier.posted.size)
    }

    @Test
    fun openingTheAppClearsEveryAlert() {
        center.raise(SottoAlert.LinkLost)
        center.raise(SottoAlert.TurnFailed("the stream dropped"))

        center.onVisibilityChanged(foreground = true)

        assertEquals("the user is here now; the tray copies are stale", AlertSlot.entries, notifier.cleared)
    }

    @Test
    fun aStandingAlertClearedByOpeningTheAppComesBackOnTheWayOut() {
        // The link is still down; the tray copy was only cleared because the user was here.
        center.raise(SottoAlert.LinkLost)
        center.onVisibilityChanged(foreground = true)

        center.onVisibilityChanged(foreground = false)

        assertEquals(2, notifier.posted.size)
    }

    @Test
    fun theNoneSinkDropsEverything() {
        // The default seam for a component wired without notifications (and for unit tests).
        AlertSink.None.raise(SottoAlert.LinkLost)
        AlertSink.None.resolve(AlertSlot.LINK_LOST)
    }
}
