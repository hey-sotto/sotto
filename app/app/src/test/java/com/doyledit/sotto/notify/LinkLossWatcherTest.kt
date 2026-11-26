// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.notify

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Unit tests for [LinkLossWatcher], the grace period between the tool loop's dial results and
 * the link-loss alert (issue #301). A single missed dial is ordinary (the Mac is asleep for a
 * moment, the network changed); only a run of them is worth telling the user about.
 */
class LinkLossWatcherTest {
    private val notifier = RecordingNotifier()
    private val watcher = LinkLossWatcher(AlertCenter(notifier), threshold = 3)

    @Test
    fun aSingleFailedDialIsNotWorthAnAlert() {
        watcher.onDialResult(opened = false)

        assertTrue(notifier.posted.isEmpty())
    }

    @Test
    fun aRunOfFailedDialsRaisesLinkLostOnce() {
        repeat(6) { watcher.onDialResult(opened = false) }

        assertEquals(listOf<SottoAlert>(SottoAlert.LinkLost), notifier.posted)
    }

    @Test
    fun aReconnectResolvesTheAlertAndResetsTheGrace() {
        repeat(3) { watcher.onDialResult(opened = false) }
        watcher.onDialResult(opened = true)

        assertTrue(AlertSlot.LINK_LOST in notifier.cleared)

        watcher.onDialResult(opened = false)
        watcher.onDialResult(opened = false)

        assertEquals("the grace period starts over after a reconnect", 1, notifier.posted.size)
    }

    @Test
    fun aFlappingLinkAlertsAgainAfterEachRecovery() {
        repeat(3) { watcher.onDialResult(opened = false) }
        watcher.onDialResult(opened = true)
        repeat(3) { watcher.onDialResult(opened = false) }

        assertEquals(2, notifier.posted.size)
    }

    @Test
    fun aReconnectAlsoResolvesThePausedNotice() {
        watcher.onDialResult(opened = true)

        assertTrue(AlertSlot.LINK_PAUSED in notifier.cleared)
    }
}
