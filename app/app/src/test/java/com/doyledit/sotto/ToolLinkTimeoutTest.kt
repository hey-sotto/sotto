// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto

import com.doyledit.sotto.notify.AlertCenter
import com.doyledit.sotto.notify.AlertSink
import com.doyledit.sotto.notify.AlertSlot
import com.doyledit.sotto.notify.RecordingNotifier
import com.doyledit.sotto.notify.SottoAlert
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Job
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** The platform's foreground-service timeout stops both loops and says so once. */
class ToolLinkTimeoutTest {
    private class CountingSink : AlertSink {
        val raised = mutableListOf<SottoAlert>()

        override fun raise(alert: SottoAlert) {
            raised.add(alert)
        }

        override fun resolve(slot: AlertSlot) = Unit
    }

    @Test
    fun timeoutCancelsBothLoopsAndPostsTheNoticeOnce() {
        val control = Job()
        val sync = Job()
        val sink = CountingSink()
        var stopped = 0
        val handler = ToolLinkTimeout(listOf(control, sync), sink) { stopped++ }

        handler.onTimeout()

        assertTrue(control.isCancelled)
        assertTrue(sync.isCancelled)
        assertEquals(listOf<SottoAlert>(SottoAlert.LinkPaused), sink.raised)
        assertEquals(1, stopped)
    }

    @Test
    fun aSecondTimeoutDoesNotPostAgain() {
        val sink = CountingSink()
        val handler = ToolLinkTimeout(listOf(Job()), sink) {}

        handler.onTimeout()
        handler.onTimeout()

        assertEquals(1, sink.raised.size)
    }

    @Test
    fun theNoticeIsOneStandingRowInItsOwnSlot() {
        val notifier = RecordingNotifier()
        val center = AlertCenter(notifier)
        val handler = ToolLinkTimeout(emptyList(), center) {}

        handler.onTimeout()
        handler.onTimeout()

        assertEquals(listOf<SottoAlert>(SottoAlert.LinkPaused), notifier.posted)
        assertTrue(SottoAlert.LinkPaused.standing)
        assertEquals("Sotto link paused, open Sotto to reconnect", SottoAlert.LinkPaused.title)
        assertTrue(AlertSlot.entries.count { it.notificationId == AlertSlot.LINK_PAUSED.notificationId } == 1)
    }

    @Test
    fun cancelledLoopsAreReallyStopped() =
        runBlocking {
            val finished = CompletableDeferred<Unit>()
            val job = Job().also { it.invokeOnCompletion { finished.complete(Unit) } }
            ToolLinkTimeout(listOf(job), AlertSink.None) {}.onTimeout()
            finished.await()
            assertTrue(job.isCancelled)
        }
}
