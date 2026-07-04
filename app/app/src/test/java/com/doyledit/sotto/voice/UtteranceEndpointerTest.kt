// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Unit tests for [UtteranceEndpointer], the hands-free end-of-utterance decision machine.
 * These are the `test:ci` assertions for docs/specs/audio.md section 4: speech onset opens
 * the capture window, an in-utterance pause shorter than the trailing-silence threshold
 * does not endpoint, a continuous trailing-silence window ends the turn, a spurious blip
 * below the 200 ms minimum is a false trigger, and the 30 s cap endpoints on its own.
 */
class UtteranceEndpointerTest {
    private class ScriptedVad(verdicts: List<Boolean>) : SpeechDetector {
        private val iterator = verdicts.iterator()

        override fun isSpeech(frame: ByteArray): Boolean = iterator.next()
    }

    private fun endpointer(
        verdicts: List<Boolean>,
        config: EndpointingConfig = EndpointingConfig(),
    ): UtteranceEndpointer = UtteranceEndpointer(config, ScriptedVad(verdicts))

    private fun UtteranceEndpointer.drive(count: Int): List<EndpointSignal> = List(count) { onFrame(FRAME) }

    @Test
    fun silenceBeforeOnsetAwaitsSpeech() {
        val verdicts = silence(5)
        val signals = endpointer(verdicts).drive(verdicts.size)

        assertTrue(signals.all { it == EndpointSignal.AwaitingSpeech })
    }

    @Test
    fun onsetBelowMinimumSpeechOnlyBuffers() {
        // The first speech frame opens the window but must not stream yet: until 200 ms of
        // speech has accrued the turn might still be a false trigger, and rule 5 forbids
        // sending a request for it. So onset yields Buffering, not Capturing.
        val verdicts = silence(2) + speech(3)
        val signals = endpointer(verdicts).drive(verdicts.size)

        assertEquals(
            listOf(
                EndpointSignal.AwaitingSpeech,
                EndpointSignal.AwaitingSpeech,
                EndpointSignal.Buffering,
                EndpointSignal.Buffering,
                EndpointSignal.Buffering,
            ),
            signals,
        )
    }

    @Test
    fun capturingBeginsOnlyOnceMinimumSpeechIsReached() {
        // 10 speech frames == 200 ms == the minimum. The tenth frame crosses the gate and
        // is the first Capturing, so the caller opens the uplink and flushes its buffer then.
        val verdicts = speech(10)
        val signals = endpointer(verdicts).drive(verdicts.size)

        assertEquals(List(9) { EndpointSignal.Buffering } + EndpointSignal.Capturing, signals)
    }

    @Test
    fun inUtterancePauseShorterThanThresholdDoesNotEndpoint() {
        // 240 ms speech, a 400 ms pause (under the 600 ms threshold), more speech, then a
        // full 600 ms of trailing silence that finally endpoints.
        val verdicts = speech(12) + silence(20) + speech(3) + silence(30)
        val signals = endpointer(verdicts).drive(verdicts.size)

        assertTrue("only the final frame may complete", signals.dropLast(1).none { it is EndpointSignal.Complete })
        assertEquals(EndpointSignal.Complete(EndpointReason.TrailingSilence), signals.last())
    }

    @Test
    fun trailingSilenceEndpointsWithTheRightReason() {
        val verdicts = speech(10) + silence(30)
        val signals = endpointer(verdicts).drive(verdicts.size)

        assertEquals(EndpointSignal.Complete(EndpointReason.TrailingSilence), signals.last())
    }

    @Test
    fun blipBelowMinimumSpeechIsAFalseTrigger() {
        // 100 ms of speech (5 frames) is under the 200 ms minimum, so the turn is discarded.
        val verdicts = speech(5) + silence(30)
        val signals = endpointer(verdicts).drive(verdicts.size)

        assertTrue("a false trigger never completes", signals.none { it is EndpointSignal.Complete })
        assertTrue("a false trigger never streams (no request sent)", signals.none { it == EndpointSignal.Capturing })
        assertEquals(EndpointSignal.FalseTrigger, signals.last())
    }

    @Test
    fun maxUtteranceCapEndpointsWithoutSilence() {
        val config = EndpointingConfig(maxUtteranceMs = 400) // 20 frames
        val verdicts = speech(20)
        val signals = endpointer(verdicts, config).drive(verdicts.size)

        assertEquals(EndpointSignal.Complete(EndpointReason.MaxUtterance), signals.last())
    }

    @Test
    fun lowEndTrailingSilenceEndpointsFaster() {
        val config = EndpointingConfig(trailingSilenceMs = 300) // 15 frames
        val verdicts = speech(10) + silence(15)
        val signals = endpointer(verdicts, config).drive(verdicts.size)

        assertEquals(EndpointSignal.Complete(EndpointReason.TrailingSilence), signals.last())
    }

    @Test
    fun completionLatchesWithoutConsumingMoreFrames() {
        // Exactly the frames needed to complete; the ScriptedVad would throw if the
        // detector were run again, proving the terminal signal short-circuits.
        val verdicts = speech(10) + silence(30)
        val endpointer = endpointer(verdicts)
        endpointer.drive(verdicts.size)

        val afterComplete = endpointer.onFrame(FRAME)

        assertEquals(EndpointSignal.Complete(EndpointReason.TrailingSilence), afterComplete)
    }

    @Test
    fun scriptedVadOverrunWithoutTerminalStateThrows() {
        // Guards the latch test above: without a terminal signal, an extra frame really does
        // run the detector and overrun the script.
        val verdicts = speech(3)
        val endpointer = endpointer(verdicts)
        endpointer.drive(verdicts.size)

        assertThrows(NoSuchElementException::class.java) { endpointer.onFrame(FRAME) }
    }

    @Test
    fun resetReArmsForTheNextTurn() {
        val verdicts = speech(10) + silence(30) + speech(10) + silence(30)
        val endpointer = endpointer(verdicts)

        endpointer.drive(40)
        endpointer.reset()
        val secondTurn = endpointer.drive(40)

        assertEquals(EndpointSignal.Complete(EndpointReason.TrailingSilence), secondTurn.last())
    }

    private companion object {
        val FRAME = ByteArray(1)

        fun speech(count: Int): List<Boolean> = List(count) { true }

        fun silence(count: Int): List<Boolean> = List(count) { false }
    }
}
