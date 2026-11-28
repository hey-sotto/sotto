// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** The start/cancel bookkeeping behind [OnDeviceDictation] (issue #440). */
class CaptureLedgerTest {
    @Test
    fun aFirstStartBeginsACapture() {
        assertEquals(CaptureStart.BEGIN, CaptureLedger().request())
    }

    @Test
    fun aStartWhileALiveCaptureRunsAdoptsIt() {
        val ledger = CaptureLedger()
        val live = ledger.begin()!!
        assertEquals(CaptureStart.ADOPT, ledger.request())
        assertTrue(ledger.mayPublish(live))
    }

    @Test
    fun aCancelledCaptureNeverPublishesEvenWhenAStartFollowsBeforeItEnds() {
        val ledger = CaptureLedger()
        val question = ledger.begin()!!
        ledger.cancel()
        // The voice loop restarts its mic while the question's recorder is still unwinding.
        ledger.request()
        assertFalse("the question's final must not become the loop's utterance", ledger.mayPublish(question))
    }

    @Test
    fun aStartAfterACancelWaitsForTheDyingCaptureThenBeginsAFreshOne() {
        val ledger = CaptureLedger()
        val question = ledger.begin()!!
        ledger.cancel()
        assertEquals(CaptureStart.DEFER, ledger.request())
        val fresh = ledger.end(question)!!
        assertTrue(ledger.launch(fresh))
        assertTrue(ledger.mayPublish(fresh))
        assertEquals(CaptureStart.ADOPT, ledger.request())
    }

    @Test
    fun aCancelAfterTheDeferredStartDropsIt() {
        val ledger = CaptureLedger()
        val question = ledger.begin()!!
        ledger.cancel()
        ledger.request()
        ledger.cancel()
        assertNull(ledger.end(question))
    }

    @Test
    fun aCaptureThatEndsNormallyLeavesTheNextStartFree() {
        val ledger = CaptureLedger()
        val capture = ledger.begin()!!
        assertNull(ledger.end(capture))
        assertEquals(CaptureStart.BEGIN, ledger.request())
    }

    @Test
    fun aStopAfterADeferredStartDropsIt() {
        val ledger = CaptureLedger()
        val dying = ledger.begin()!!
        ledger.cancel()
        assertEquals(CaptureStart.DEFER, ledger.request())
        // Push-to-talk released before the old capture finished unwinding.
        assertTrue("the caller must settle the state the dropped start published", ledger.dropPending())
        assertNull("no hot mic may begin after the stop", ledger.end(dying))
    }

    @Test
    fun aStopWithNoDeferredStartDropsNothing() {
        val ledger = CaptureLedger()
        ledger.begin()
        assertFalse(ledger.dropPending())
    }

    @Test
    fun aDiscardedCapturePublishesNothingNotEvenAnError() {
        val ledger = CaptureLedger()
        val capture = ledger.begin()!!
        var published = 0
        ledger.publishIfLive(capture) { published++ }
        ledger.cancel()
        ledger.publishIfLive(capture) { published++ }
        assertEquals(1, published)
    }

    @Test
    fun aStopAfterTheHandOffButBeforeTheLaunchDiscardsTheFreshCapture() {
        val ledger = CaptureLedger()
        val dying = ledger.begin()!!
        ledger.cancel()
        ledger.request()
        // The capture thread has taken the deferred start: it now owns a fresh capture.
        val fresh = ledger.end(dying)!!
        assertTrue("the stop must still count as dropping a start", ledger.dropPending())
        assertFalse("the mic must not open for it", ledger.launch(fresh))
    }

    @Test
    fun aStartMadeBeforeTheLaunchAdoptsTheFreshCapture() {
        val ledger = CaptureLedger()
        val dying = ledger.begin()!!
        ledger.cancel()
        ledger.request()
        val fresh = ledger.end(dying)!!
        assertEquals(CaptureStart.ADOPT, ledger.request())
        assertTrue(ledger.launch(fresh))
    }

    @Test
    fun aRacingBeginAdoptsTheCaptureAlreadyRunning() {
        val ledger = CaptureLedger()
        ledger.begin()!!
        assertNull(ledger.begin())
    }
}
