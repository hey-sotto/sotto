// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.diagnostics

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** The last-24-hours summary the diagnostics screen leads with (issue #464, Task 5). */
class DiagnosticsSummaryTest {
    private val hour = 3_600_000L
    private val now = 100 * hour
    private val context = DeviceContext(NetworkKind.WIFI, screenOn = true, dozing = false, batterySaver = false)

    private fun drop(
        at: Long,
        failure: LinkFailure = LinkFailure.TIMEOUT,
    ) = LinkEvent(at, LinkPlane.CONTROL, false, failure, null, null, 1, context)

    private fun ok(at: Long) = LinkEvent(at, LinkPlane.CONTROL, true, null, null, null, 1, context)

    private fun turn(
        at: Long,
        mic: Long? = null,
        transcript: Long? = null,
        firstByte: Long? = null,
        audio: Long? = null,
    ) = TurnEvent(at, TurnMode.VOICE_APP, ServedBy.MAC, true, null, mic, transcript, firstByte, audio)

    @Test
    fun anEmptyLogGivesZerosAndNulls() {
        val s = DiagnosticsSummary.of(emptyList(), now)
        assertEquals(0, s.linkDrops24h)
        assertNull(s.commonestFailure)
        assertEquals(0, s.nearMisses24h)
        assertEquals(0, s.turns24h)
        assertEquals(StageMillis(null, null, null, null), s.medianMillis)
        assertEquals(StageMillis(null, null, null, null), s.slowestMillis)
    }

    @Test
    fun countsOnlyTheLast24HoursAndOnlyFailedLinkEvents() {
        val events =
            listOf(
                drop(now - 25 * hour),
                drop(now - 23 * hour),
                drop(now - hour, LinkFailure.REFUSED),
                ok(now - hour),
                WakeEvent(now - 25 * hour, WakeKind.NEAR_MISS, 0.2f, 0.3f, null),
                WakeEvent(now - hour, WakeKind.NEAR_MISS, 0.2f, 0.3f, null),
                WakeEvent(now - hour, WakeKind.ACCEPTED, 0.5f, 0.3f, null),
                turn(now - 30 * hour),
                turn(now - hour),
            )
        val s = DiagnosticsSummary.of(events, now)
        assertEquals(2, s.linkDrops24h)
        assertEquals(1, s.nearMisses24h)
        assertEquals(1, s.turns24h)
    }

    @Test
    fun theCommonestFailureWinsAndTiesBreakByEnumOrder() {
        val commonest =
            listOf(
                drop(now - 1, LinkFailure.REFUSED),
                drop(now - 2, LinkFailure.TIMEOUT),
                drop(now - 3, LinkFailure.TIMEOUT),
            )
        assertEquals(LinkFailure.TIMEOUT, DiagnosticsSummary.of(commonest, now).commonestFailure)
        val tie = listOf(drop(now - 1, LinkFailure.REFUSED), drop(now - 2, LinkFailure.TIMEOUT))
        assertEquals(LinkFailure.TIMEOUT, DiagnosticsSummary.of(tie, now).commonestFailure)
    }

    @Test
    fun medianAndSlowestPerStageIgnoreNulls() {
        val events =
            listOf(
                turn(now - 1, mic = 100, transcript = 400, firstByte = null, audio = 50),
                turn(now - 2, mic = 300, transcript = null, firstByte = null, audio = 70),
                turn(now - 3, mic = 200, transcript = 800, firstByte = null, audio = null),
            )
        val s = DiagnosticsSummary.of(events, now)
        assertEquals(StageMillis(200, 600, null, 60), s.medianMillis)
        assertEquals(StageMillis(300, 800, null, 70), s.slowestMillis)
    }
}
