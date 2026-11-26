// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.a11y

import com.doyledit.sotto.diagnostics.DeviceContext
import com.doyledit.sotto.diagnostics.DiagnosticsWords
import com.doyledit.sotto.diagnostics.LinkEvent
import com.doyledit.sotto.diagnostics.LinkFailure
import com.doyledit.sotto.diagnostics.LinkPlane
import com.doyledit.sotto.diagnostics.NetworkKind
import com.doyledit.sotto.diagnostics.ServedBy
import com.doyledit.sotto.diagnostics.StageMillis
import com.doyledit.sotto.diagnostics.Summary
import com.doyledit.sotto.diagnostics.TurnEvent
import com.doyledit.sotto.diagnostics.TurnMode
import com.doyledit.sotto.diagnostics.WakeEvent
import com.doyledit.sotto.diagnostics.WakeKind
import org.junit.Assert.assertEquals
import org.junit.Test

/** The pinned TalkBack wording for the diagnostics screen (issue #464, Task 5). */
class SpokenDiagnosticsTest {
    private val ctx = DeviceContext(NetworkKind.WIFI, screenOn = false, dozing = true, batterySaver = false)

    @Test
    fun anEmptySummaryIsOneSentence() {
        val empty = Summary(0, null, 0, 0, StageMillis(null, null, null, null), StageMillis(null, null, null, null))
        assertEquals(
            "Last 24 hours: no link drops. No wake near misses. No turns.",
            SpokenText.Diagnostics.summary(empty),
        )
    }

    @Test
    fun aFullSummaryNamesTheCauseAndSpeaksSecondsAndMilliseconds() {
        val s =
            Summary(
                linkDrops24h = 3,
                commonestFailure = LinkFailure.TIMEOUT,
                nearMisses24h = 1,
                turns24h = 2,
                medianMillis = StageMillis(200, 1_500, null, 60),
                slowestMillis = StageMillis(300, 2_000, null, 70),
            )
        assertEquals(
            "Last 24 hours: 3 link drops, most often timed out. 1 wake near miss. 2 turns. " +
                "Median mic open delay 200 milliseconds, slowest 300 milliseconds. " +
                "Median speech end to transcript 1.5 seconds, slowest 2 seconds. " +
                "Median first reply to first audio 60 milliseconds, slowest 70 milliseconds.",
            SpokenText.Diagnostics.summary(s),
        )
    }

    @Test
    fun aLinkRowReadsTimeThenPlaneThenOutcome() {
        val e = LinkEvent(0, LinkPlane.CONTROL, false, LinkFailure.DROPPED, null, 4_000, 3, ctx)
        assertEquals(
            "10:42. Tools link failed, the connection dropped, after 4 seconds, 3 times. Wi-Fi, screen off, dozing.",
            SpokenText.Diagnostics.event(e, "10:42"),
        )
    }

    @Test
    fun aWakeRowSpeaksScoresAsPercent() {
        val e = WakeEvent(0, WakeKind.NEAR_MISS, 0.13f, 0.30f, null)
        assertEquals(
            "10:42. Wake near miss, score 13 percent, needed 30 percent.",
            SpokenText.Diagnostics.event(e, "10:42"),
        )
    }

    @Test
    fun aTurnRowSpeaksTheStagesItReached() {
        val e = TurnEvent(0, TurnMode.VOICE_OVERLAY, ServedBy.MAC, true, null, 250, null, 900, null)
        assertEquals(
            "10:42. Voice turn from the overlay, answered by your Mac. Mic open delay 250 milliseconds. " +
                "Transcript to first reply 900 milliseconds.",
            SpokenText.Diagnostics.event(e, "10:42"),
        )
    }

    @Test
    fun durationsThatRoundToOneSecondAreSingular() {
        assertEquals("1 second", DiagnosticsWords.spokenDuration(1_000))
        assertEquals("1 second", DiagnosticsWords.spokenDuration(1_040))
        assertEquals("1.1 seconds", DiagnosticsWords.spokenDuration(1_100))
        assertEquals("2 seconds", DiagnosticsWords.spokenDuration(2_000))
        assertEquals("999 milliseconds", DiagnosticsWords.spokenDuration(999))
    }

    @Test
    fun theStatementSaysWhatIsNotStoredWithoutDenyingNumbersInGeneral() {
        assertEquals(
            "Stays on this phone. No audio, no words you said, no contact names or phone numbers.",
            DiagnosticsWords.STAYS_ON_PHONE,
        )
    }

    @Test
    fun theFooterIsSingularForOneHiddenEvent() {
        assertEquals(
            "1 older event is not shown. Export as text includes everything.",
            DiagnosticsWords.olderNotShown(1),
        )
        assertEquals(
            "51 older events are not shown. Export as text includes everything.",
            DiagnosticsWords.olderNotShown(51),
        )
    }
}
