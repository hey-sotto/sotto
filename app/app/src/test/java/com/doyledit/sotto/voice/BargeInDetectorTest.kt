// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Unit tests for [BargeInDetector], the talk-over-the-speaker decision from
 * docs/specs/audio.md section 4 rule 6. A confident run of speech frames fires barge-in;
 * a single spurious frame does not; and once fired the detector latches until reset, so a
 * turn is cancelled exactly once.
 */
class BargeInDetectorTest {
    private class ScriptedVad(verdicts: List<Boolean>) : SpeechDetector {
        private val iterator = verdicts.iterator()

        override fun isSpeech(frame: ByteArray): Boolean = iterator.next()
    }

    private fun detector(
        verdicts: List<Boolean>,
        config: EndpointingConfig = EndpointingConfig(),
    ): BargeInDetector = BargeInDetector(config, ScriptedVad(verdicts))

    private fun BargeInDetector.drive(count: Int): List<Boolean> = List(count) { onFrame(FRAME) }

    @Test
    fun silenceNeverBargesIn() {
        val detector = detector(silence(20))

        assertTrue(detector.drive(20).none { it })
        assertFalse(detector.isTriggered)
    }

    @Test
    fun aSingleSpuriousFrameDoesNotBargeIn() {
        // Speech never runs long enough (6 frames) to be confident; the silence resets it.
        val verdicts = listOf(true, false, true, true, false, true, false)
        val detector = detector(verdicts)

        assertTrue(detector.drive(verdicts.size).none { it })
    }

    @Test
    fun aConfidentRunBargesInOnTheThresholdFrame() {
        val detector = detector(speech(6))

        val results = detector.drive(6)

        assertEquals(List(5) { false } + true, results)
        assertTrue(detector.isTriggered)
    }

    @Test
    fun onsetRunResetsAfterSilence() {
        // A 3-frame run, a silence, then a full 6-frame run that fires on its last frame.
        val verdicts = speech(3) + silence(1) + speech(6)
        val detector = detector(verdicts)

        val results = detector.drive(verdicts.size)

        assertEquals(verdicts.size - 1, results.indexOfFirst { it })
    }

    @Test
    fun triggerLatchesWithoutConsumingMoreFrames() {
        // Exactly the frames to fire; the ScriptedVad would throw if run again, proving the
        // latch short-circuits the detector.
        val detector = detector(speech(6))
        detector.drive(6)

        assertTrue(detector.onFrame(FRAME))
        assertTrue(detector.onFrame(FRAME))
    }

    @Test
    fun resetReArmsForTheNextTurn() {
        val detector = detector(speech(6))
        detector.drive(6)

        detector.reset()

        assertFalse(detector.isTriggered)
    }

    @Test
    fun customOnsetThresholdTightensBargeIn() {
        val config = EndpointingConfig(bargeInOnsetMs = 40) // 2 frames
        val detector = detector(speech(2), config)

        val results = detector.drive(2)

        assertEquals(listOf(false, true), results)
    }

    private companion object {
        val FRAME = ByteArray(1)

        fun speech(count: Int): List<Boolean> = List(count) { true }

        fun silence(count: Int): List<Boolean> = List(count) { false }
    }
}
