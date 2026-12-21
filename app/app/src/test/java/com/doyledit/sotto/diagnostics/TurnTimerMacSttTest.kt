// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.diagnostics

import com.doyledit.sotto.voice.macstt.MacSttOutcome
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class TurnTimerMacSttTest {
    private var mono = 1_000L
    private val log = RecordingDiagnosticsLog()
    private val timer = TurnTimer(log, wallClock = { mono }, monotonicClock = { mono })
    private val turns get() = log.events.filterIsInstance<TurnEvent>()

    private fun voiceTurn(note: () -> Unit = {}) {
        timer.begin(TurnMode.VOICE_APP)
        timer.mark(TurnStage.MIC_OPEN)
        note()
        timer.mark(TurnStage.FINAL_TRANSCRIPT)
        timer.finish(ServedBy.MAC, ok = false, failure = LinkFailure.TIMEOUT)
    }

    @Test
    fun theMacOutcomeAndTimingsRideTheTurnEvent() {
        voiceTurn { timer.noteMacStt(MacSttOutcome.OK, waitMillis = 120, responseMillis = 85) }
        val event = turns.last()
        assertEquals(MacSttOutcome.OK, event.macStt)
        assertEquals(120L, event.macSttWaitMillis)
        assertEquals(85L, event.macSttResponseMillis)
    }

    @Test
    fun aTurnWithNoMacOutcomeLeavesTheFieldsNull() {
        voiceTurn()
        assertNull(turns.single().macStt)
        assertNull(turns.single().macSttWaitMillis)
    }

    @Test
    fun theLogLineHoldsTheOutcomeWordAndNeverTheTranscriptOrAName() {
        voiceTurn { timer.noteMacStt(MacSttOutcome.SKIPPED_RTT, waitMillis = null, responseMillis = null) }
        val json =
            Json {
                classDiscriminator = "type"
                encodeDefaults = true
            }
        val line = json.encodeToString<DiagnosticsEvent>(turns.single())
        assertTrue(line, line.contains("\"mac_stt\":\"skipped_rtt\""))
        for (secret in listOf("Zoey", "Text Tom", "how are you")) assertFalse(line.contains(secret))
    }
}
