// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.diagnostics

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** One collapse rule for every plane (issue #464, Task 2). */
class LinkEventCollapserTest {
    private var now = 1_000L
    private val log = RecordingDiagnosticsLog()

    private fun collapser(okMinIntervalMillis: Long = 0L) =
        LinkEventCollapser(
            log,
            LinkPlane.CONTROL,
            FakeDeviceContext,
            clock = { now },
            okMinIntervalMillis = okMinIntervalMillis,
        )

    @Test
    fun repeatedIdenticalFailuresBecomeOneEventWhenTheStreakEnds() {
        val c = collapser()
        repeat(3) {
            c.failure(LinkFailure.TIMEOUT)
            now += 2_000
        }
        assertTrue("nothing is written while the streak runs", log.events.isEmpty())

        c.ok()

        assertEquals(2, log.links.size)
        assertEquals(3, log.links[0].repeats)
        assertEquals(false, log.links[0].ok)
        assertEquals(1_000L, log.links[0].atMillis)
        assertEquals(true, log.links[1].ok)
    }

    @Test
    fun aDifferentFailureEndsTheStreak() {
        val c = collapser()
        c.failure(LinkFailure.TIMEOUT)
        c.failure(LinkFailure.HTTP_STATUS, 503)
        c.failure(LinkFailure.HTTP_STATUS, 502)
        c.flush()

        assertEquals(
            listOf(LinkFailure.TIMEOUT to null, LinkFailure.HTTP_STATUS to 503, LinkFailure.HTTP_STATUS to 502),
            log.links.map { it.failure to it.httpStatus },
        )
    }

    @Test
    fun aContinuingStreakIsWrittenEveryFiveMinutesSoALongOutageShows() {
        val c = collapser()
        // A 60 s backoff ladder for 11 minutes.
        repeat(12) {
            c.failure(LinkFailure.TIMEOUT)
            now += 60_000
        }
        c.flush()

        assertTrue("an outage in progress is already visible: ${log.links.size}", log.links.size >= 2)
        assertEquals(12, log.links.sumOf { it.repeats })
        assertTrue("one line per five minutes, not one per dial", log.links.size <= 4)
    }

    @Test
    fun aDayOfBackoffDialsStaysUnderThreeHundredEvents() {
        val c = collapser()
        repeat(24 * 60) {
            c.failure(LinkFailure.TIMEOUT)
            now += 60_000
        }
        c.flush()
        assertTrue("events: ${log.links.size}", log.links.size <= 24 * 60 / 5 + 1)
    }

    @Test
    fun successesCanBeRateLimited() {
        val c = collapser(okMinIntervalMillis = 60_000)
        c.ok()
        now += 10_000
        c.ok()
        now += 60_000
        c.ok()
        assertEquals(2, log.links.count { it.ok })
    }

    @Test
    fun aRateLimitedSuccessStillEndsAFailureStreak() {
        val c = collapser(okMinIntervalMillis = 60_000)
        c.ok()
        now += 1_000
        c.failure(LinkFailure.TIMEOUT)
        now += 1_000
        c.ok()
        assertEquals(listOf(true, false), log.links.map { it.ok })
    }
}
