// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.oww

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The streaming enrollment clustering: a run of above-floor hops is one utterance, closed by a
 * gap; its peak is captured only if it clears the noise floor.
 */
class EnrollmentPeakCollectorTest {
    private val gap = FloatArray(EnrollmentPeakCollector.GAP_HOPS) { 0f }.toList()

    private fun EnrollmentPeakCollector.feed(scores: List<Float>): List<Float> = scores.mapNotNull { onScore(it) }

    @Test
    fun capturesThePeakOfAnUtteranceAfterTheGap() {
        val c = EnrollmentPeakCollector()
        // Rising then falling utterance, then silence closes it.
        assertTrue(c.feed(listOf(0.1f, 0.4f, 0.65f, 0.5f)).isEmpty()) // no gap yet
        val captured = c.feed(gap)
        assertEquals(listOf(0.65f), captured)
        assertEquals(listOf(0.65f), c.peaks)
    }

    @Test
    fun ignoresUtterancesBelowTheCaptureFloor() {
        val c = EnrollmentPeakCollector()
        // A mumble that peaks at 0.12 (above FLOOR, below CAPTURE_MIN) is dropped.
        c.feed(listOf(0.06f, 0.12f, 0.08f))
        assertNull(c.onScore(0f))
        c.feed(gap)
        assertTrue(c.peaks.isEmpty())
    }

    @Test
    fun separatesTwoUtterancesByTheGap() {
        val c = EnrollmentPeakCollector()
        c.feed(listOf(0.3f, 0.5f, 0.7f))
        c.feed(gap)
        c.feed(listOf(0.4f, 0.5f, 0.55f))
        c.feed(gap)
        assertEquals(listOf(0.7f, 0.55f), c.peaks)
    }

    @Test
    fun rejectsAShortNoiseTransient() {
        val c = EnrollmentPeakCollector()
        // A loud but brief blip (fewer than MIN_ACTIVE_HOPS above the floor) is not a phrase,
        // so it does not count even though its peak clears CAPTURE_MIN.
        c.feed(listOf(0.7f, 0.6f))
        c.feed(gap)
        assertTrue(c.peaks.isEmpty())
    }

    @Test
    fun aShortDipDoesNotSplitOneUtterance() {
        val c = EnrollmentPeakCollector()
        // One quiet hop (fewer than GAP_HOPS) mid-utterance does not close it.
        c.feed(listOf(0.3f, 0.6f, 0f, 0.7f))
        c.feed(gap)
        assertEquals(listOf(0.7f), c.peaks) // a single utterance peaking at 0.7, not two
    }

    @Test
    fun tracksTheInProgressPeakForTheLiveGraph() {
        val c = EnrollmentPeakCollector()
        c.onScore(0.3f)
        c.onScore(0.55f)
        assertTrue(c.active)
        assertEquals(0.55f, c.currentPeak, 0f)
    }

    @Test
    fun resetClearsEverything() {
        val c = EnrollmentPeakCollector()
        c.feed(listOf(0.6f))
        c.feed(gap)
        c.reset()
        assertTrue(c.peaks.isEmpty())
        assertEquals(0f, c.currentPeak, 0f)
    }
}
