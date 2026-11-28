// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.diagnostics

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class TurnTimerTest {
    private var now = 1_000L
    private val log = RecordingDiagnosticsLog()
    private var mono = 1_000L
    private val timer = TurnTimer(log, wallClock = { now }, monotonicClock = { mono })

    private fun at(
        millis: Long,
        block: () -> Unit,
    ) {
        now = millis
        mono = millis
        block()
    }

    private val turns get() = log.events.filterIsInstance<TurnEvent>()

    @Test
    fun `a full voice turn yields the four durations`() {
        at(1_000) { timer.begin(TurnMode.VOICE_OVERLAY) }
        at(1_300) { timer.mark(TurnStage.MIC_OPEN) }
        at(3_000) { timer.mark(TurnStage.SPEECH_END) }
        at(3_400) { timer.mark(TurnStage.FINAL_TRANSCRIPT) }
        at(4_000) { timer.mark(TurnStage.FIRST_BYTE) }
        at(4_250) { timer.mark(TurnStage.FIRST_AUDIO) }
        at(6_000) { timer.finish(ServedBy.MAC, ok = true, failure = null) }

        val event = turns.single()
        assertEquals(TurnMode.VOICE_OVERLAY, event.mode)
        assertEquals(ServedBy.MAC, event.servedBy)
        assertTrue(event.ok)
        assertEquals(300L, event.wakeToMicOpenMillis)
        assertEquals(400L, event.speechEndToTranscriptMillis)
        assertEquals(600L, event.transcriptToFirstByteMillis)
        assertEquals(250L, event.firstByteToFirstAudioMillis)
        assertEquals(6_000L, event.atMillis)
    }

    @Test
    fun `a typed turn has no mic stages`() {
        at(1_000) { timer.begin(TurnMode.TYPED) }
        at(1_500) { timer.mark(TurnStage.FIRST_BYTE) }
        at(2_000) { timer.finish(ServedBy.MAC, ok = true, failure = null) }

        val event = turns.single()
        assertEquals(TurnMode.TYPED, event.mode)
        assertNull(event.wakeToMicOpenMillis)
        assertNull(event.speechEndToTranscriptMillis)
        assertNull(event.transcriptToFirstByteMillis)
        assertNull(event.firstByteToFirstAudioMillis)
    }

    @Test
    fun `a failed turn that never reached audio is recorded with the stages it reached`() {
        at(1_000) { timer.begin(TurnMode.VOICE_APP) }
        at(1_200) { timer.mark(TurnStage.MIC_OPEN) }
        at(2_000) { timer.mark(TurnStage.SPEECH_END) }
        at(2_100) { timer.mark(TurnStage.FINAL_TRANSCRIPT) }
        at(2_600) { timer.finish(ServedBy.MAC, ok = false, failure = LinkFailure.TIMEOUT) }

        val event = turns.single()
        assertFalse(event.ok)
        assertEquals(LinkFailure.TIMEOUT, event.failure)
        assertEquals(200L, event.wakeToMicOpenMillis)
        assertEquals(100L, event.speechEndToTranscriptMillis)
        assertNull(event.transcriptToFirstByteMillis)
        assertNull(event.firstByteToFirstAudioMillis)
    }

    @Test
    fun `a successful voice turn waits for first audio before it is recorded`() {
        at(1_000) { timer.begin(TurnMode.VOICE_APP) }
        at(2_000) { timer.mark(TurnStage.FINAL_TRANSCRIPT) }
        at(2_500) { timer.mark(TurnStage.FIRST_BYTE) }
        at(2_600) { timer.finish(ServedBy.MAC, ok = true, failure = null) }
        assertTrue(turns.isEmpty())

        at(2_900) { timer.mark(TurnStage.FIRST_AUDIO) }

        val event = turns.single()
        assertEquals(400L, event.firstByteToFirstAudioMillis)
        assertTrue(event.ok)
    }

    @Test
    fun `settle records a finished voice turn that never spoke`() {
        at(1_000) { timer.begin(TurnMode.VOICE_APP) }
        at(2_000) { timer.mark(TurnStage.FINAL_TRANSCRIPT) }
        at(2_600) { timer.finish(ServedBy.ON_DEVICE, ok = true, failure = null) }

        at(3_000) { timer.settle() }

        val event = turns.single()
        assertEquals(ServedBy.ON_DEVICE, event.servedBy)
        assertNull(event.firstByteToFirstAudioMillis)
    }

    @Test
    fun `a second begin closes the first turn as not ok`() {
        at(1_000) { timer.begin(TurnMode.VOICE_APP) }
        at(2_000) { timer.mark(TurnStage.FINAL_TRANSCRIPT) }
        at(3_000) { timer.begin(TurnMode.TYPED) }

        val event = turns.single()
        assertEquals(TurnMode.VOICE_APP, event.mode)
        assertFalse(event.ok)
        assertTrue(timer.isOpen)
    }

    @Test
    fun `finish with no begin records nothing`() {
        timer.finish(ServedBy.MAC, ok = true, failure = null)
        timer.mark(TurnStage.FIRST_AUDIO)
        assertTrue(turns.isEmpty())
    }

    @Test
    fun `a repeated mark keeps the first`() {
        at(1_000) { timer.begin(TurnMode.VOICE_APP) }
        at(1_100) { timer.mark(TurnStage.MIC_OPEN) }
        at(1_900) { timer.mark(TurnStage.MIC_OPEN) }
        at(2_000) { timer.finish(ServedBy.MAC, ok = false, failure = null) }

        assertEquals(100L, turns.single().wakeToMicOpenMillis)
    }

    @Test
    fun `discardUnsent drops a turn that never reached a transcript`() {
        at(1_000) { timer.begin(TurnMode.VOICE_APP) }
        at(1_100) { timer.mark(TurnStage.MIC_OPEN) }

        timer.discardUnsent()

        assertFalse(timer.isOpen)
        assertTrue(turns.isEmpty())
    }

    @Test
    fun `discardUnsent keeps a turn that was sent`() {
        at(1_000) { timer.begin(TurnMode.VOICE_APP) }
        at(1_100) { timer.mark(TurnStage.FINAL_TRANSCRIPT) }

        timer.discardUnsent()

        assertTrue(timer.isOpen)
    }

    @Test
    fun `a finished turn held for audio is no longer running`() {
        at(1_000) { timer.begin(TurnMode.VOICE_APP) }
        at(2_000) { timer.mark(TurnStage.FINAL_TRANSCRIPT) }
        at(2_600) { timer.finish(ServedBy.MAC, ok = true, failure = null) }

        assertFalse(timer.isOpen)

        at(3_000) { timer.begin(TurnMode.VOICE_APP) }

        assertTrue(turns.single().ok)
        assertTrue(timer.isOpen)
    }

    @Test
    fun `durations use the monotonic clock when the wall clock steps back`() {
        now = 1_000_000
        mono = 5_000
        timer.begin(TurnMode.VOICE_APP)
        mono = 5_100
        now = 1_000_100
        timer.mark(TurnStage.FINAL_TRANSCRIPT)
        // The wall clock is corrected back 3 s while the turn runs.
        now = 997_700
        mono = 5_700
        timer.mark(TurnStage.FIRST_BYTE)
        mono = 5_900
        timer.mark(TurnStage.FIRST_AUDIO)
        timer.finish(ServedBy.MAC, ok = true, failure = null)

        val event = turns.single()
        assertEquals(600L, event.transcriptToFirstByteMillis)
        assertEquals(200L, event.firstByteToFirstAudioMillis)
        assertEquals(997_700L, event.atMillis)
    }

    @Test
    fun `a sent turn is not awaiting speech but an unsent voice turn is`() {
        at(1_000) { timer.begin(TurnMode.VOICE_APP) }
        assertTrue(timer.isAwaitingSpeech)

        at(2_000) { timer.mark(TurnStage.FINAL_TRANSCRIPT) }
        assertFalse(timer.isAwaitingSpeech)
    }

    @Test
    fun `a typed turn is never awaiting speech`() {
        at(1_000) { timer.begin(TurnMode.TYPED) }
        assertFalse(timer.isAwaitingSpeech)
    }

    @Test
    fun `discardUnsent records a turn whose mic never opened as a failed turn`() {
        at(1_000) { timer.begin(TurnMode.VOICE_OVERLAY) }

        at(2_500) { timer.discardUnsent() }

        val event = turns.single()
        assertFalse(event.ok)
        assertEquals(LinkFailure.OTHER, event.failure)
        assertNull(event.wakeToMicOpenMillis)
        assertFalse(timer.isOpen)
    }

    @Test
    fun `discardUnsent leaves a mic that is still opening alone`() {
        at(1_000) { timer.begin(TurnMode.VOICE_APP) }

        at(1_400) { timer.discardUnsent() }

        assertTrue(turns.isEmpty())
        assertFalse(timer.isOpen)
    }

    @Test
    fun `abandon ignores an unsent voice turn but ends a sent one`() {
        at(1_000) { timer.begin(TurnMode.VOICE_APP) }
        at(1_100) { timer.mark(TurnStage.MIC_OPEN) }
        timer.abandon(ServedBy.MAC)
        assertTrue(turns.isEmpty())
        assertTrue(timer.isOpen)

        at(2_000) { timer.mark(TurnStage.FINAL_TRANSCRIPT) }
        timer.abandon(ServedBy.MAC)

        assertFalse(turns.single().ok)
    }

    @Test
    fun `a stale serial cannot mark or finish the current turn`() {
        at(1_000) { timer.begin(TurnMode.VOICE_APP) }
        val old = timer.serial
        at(2_000) { timer.begin(TurnMode.VOICE_APP) }

        at(2_100) { timer.markFor(old, TurnStage.FIRST_BYTE) }
        at(2_200) { timer.finishFor(old, ServedBy.MAC, ok = true, failure = null) }

        assertTrue(timer.isOpen)
        assertEquals(1, turns.size)
    }

    @Test
    fun `a turn open when the log is cleared is never written after it`() {
        at(1_000) { timer.begin(TurnMode.VOICE_APP) }
        at(1_300) { timer.mark(TurnStage.MIC_OPEN) }
        kotlinx.coroutines.runBlocking { log.clear() }
        at(2_000) { timer.finish(ServedBy.MAC, ok = true, failure = null) }

        // The next begin settles the held turn: only the new one is written.
        at(3_000) { timer.begin(TurnMode.TYPED) }
        at(3_500) { timer.finish(ServedBy.MAC, ok = true, failure = null) }
        assertEquals(listOf(TurnMode.TYPED), turns.map { it.mode })
    }
}
