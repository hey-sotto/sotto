// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.macstt

import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class MacLinkStatusTest {
    private var now = 0L
    private val probe = FakeHealthProbe(LinkHealth(rttMillis = 40, sttAvailable = true))
    private val status = MacLinkStatus(probe) { now }

    @Test
    fun noMeasurementMeansProceedAndAssumeTwentyFiveMillisTwice() {
        assertNull(status.gate())
        assertEquals(25L, status.workingRttMillis())
    }

    @Test
    fun aFreshMeasurementIsUsedAsTheWorkingRtt() =
        runTest {
            status.refresh()
            assertNull(status.gate())
            assertEquals(40L, status.measuredRttMillis())
        }

    @Test
    fun aMeasurementOlderThanSixtySecondsIsIgnored() =
        runTest {
            status.refresh()
            now = 60_001
            assertNull(status.measuredRttMillis())
            assertNull(status.gate())
        }

    @Test
    fun anRttOver150SkipsTheUploadForThatSession() =
        runTest {
            probe.next = LinkHealth(rttMillis = 151, sttAvailable = true)
            status.refresh()
            assertEquals(MacSttOutcome.SKIPPED_RTT, status.gate())
        }

    @Test
    fun anRttOfExactly150StillUploads() =
        runTest {
            probe.next = LinkHealth(rttMillis = 150, sttAvailable = true)
            status.refresh()
            assertNull(status.gate())
        }

    @Test
    fun aMacThatReportsNoSttIsUnavailable() =
        runTest {
            probe.next = LinkHealth(rttMillis = 20, sttAvailable = false)
            status.refresh()
            assertEquals(MacSttOutcome.SKIPPED_UNAVAILABLE, status.gate())
        }

    @Test
    fun aFailedProbeIsUnavailableUntilTheNextGoodOne() =
        runTest {
            probe.next = null
            status.refresh()
            assertEquals(MacSttOutcome.SKIPPED_UNAVAILABLE, status.gate())
            probe.next = LinkHealth(rttMillis = 20, sttAvailable = true)
            status.refresh()
            assertNull(status.gate())
        }

    @Test
    fun aFailedProbeStopsCountingAfterSixtySeconds() =
        runTest {
            probe.next = null
            status.refresh()
            now = 61_000
            assertNull(status.gate())
        }

    @Test
    fun theTimeoutRuleIs350Plus50PerSecondPlusTwiceRttCappedAt900() {
        assertEquals(590L, MacTimeout.millis(speechSeconds = 4.0, rttMillis = 20))
        assertEquals(900L, MacTimeout.millis(speechSeconds = 30.0, rttMillis = 100))
        assertEquals(400L, MacTimeout.millis(speechSeconds = 0.0, rttMillis = 25))
    }
}
