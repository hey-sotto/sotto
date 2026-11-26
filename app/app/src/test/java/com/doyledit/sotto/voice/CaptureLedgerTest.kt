// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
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
        val live = ledger.begin()
        assertEquals(CaptureStart.ADOPT, ledger.request())
        assertTrue(ledger.mayPublish(live))
    }

    @Test
    fun aCancelledCaptureNeverPublishesEvenWhenAStartFollowsBeforeItEnds() {
        val ledger = CaptureLedger()
        val question = ledger.begin()
        ledger.cancel()
        // The voice loop restarts its mic while the question's recorder is still unwinding.
        ledger.request()
        assertFalse("the question's final must not become the loop's utterance", ledger.mayPublish(question))
    }

    @Test
    fun aStartAfterACancelWaitsForTheDyingCaptureThenBeginsAFreshOne() {
        val ledger = CaptureLedger()
        val question = ledger.begin()
        ledger.cancel()
        assertEquals(CaptureStart.DEFER, ledger.request())
        assertTrue("the deferred start begins when the old capture ends", ledger.end(question))
        val fresh = ledger.begin()
        assertTrue(ledger.mayPublish(fresh))
        assertEquals(CaptureStart.ADOPT, ledger.request())
    }

    @Test
    fun aCancelAfterTheDeferredStartDropsIt() {
        val ledger = CaptureLedger()
        val question = ledger.begin()
        ledger.cancel()
        ledger.request()
        ledger.cancel()
        assertFalse(ledger.end(question))
    }

    @Test
    fun aCaptureThatEndsNormallyLeavesTheNextStartFree() {
        val ledger = CaptureLedger()
        val capture = ledger.begin()
        assertFalse(ledger.end(capture))
        assertEquals(CaptureStart.BEGIN, ledger.request())
    }
}
