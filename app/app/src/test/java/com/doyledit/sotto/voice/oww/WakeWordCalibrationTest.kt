// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.oww

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The per-user threshold recommendation: sit below the owner's soft utterances, but never below
 * the near-miss safety floor, never above the shout cap, and stay robust to one bad sample.
 */
class WakeWordCalibrationTest {
    @Test
    fun tooFewSamplesKeepsTheDefault() {
        assertEquals(OwwDetector.DEFAULT_THRESHOLD, WakeWordCalibration.recommend(listOf(0.7f, 0.6f)), 0f)
    }

    @Test
    fun atExactlyTheMinimumItCalibrates() {
        // Three peaks (MIN_SAMPLES) is the first count that calibrates from the voice rather than
        // returning the shipped default unchanged (two peaks keep it, per the test above).
        val t = WakeWordCalibration.recommend(listOf(0.6f, 0.65f, 0.7f))
        assertNotEquals(OwwDetector.DEFAULT_THRESHOLD, t)
    }

    @Test
    fun sitsBelowTheOwnersSofterUtterances() {
        // Peaks around 0.5-0.7; the threshold should land a little under the low end, well within
        // [SAFETY_FLOOR, MAX_THRESHOLD].
        val t = WakeWordCalibration.recommend(listOf(0.52f, 0.55f, 0.6f, 0.68f, 0.7f))
        assertTrue("expected below the softest peak", t < 0.52f)
        assertTrue("expected above the safety floor", t >= WakeWordCalibration.SAFETY_FLOOR)
    }

    @Test
    fun oneBreathyOutlierDoesNotTankTheThreshold() {
        // Four solid utterances and one breathy 0.13: the low percentile ignores the outlier, so
        // the threshold reflects the real utterances, not the dud.
        val t = WakeWordCalibration.recommend(listOf(0.13f, 0.55f, 0.58f, 0.6f, 0.63f))
        assertTrue("outlier should not drag the threshold near 0.13", t > 0.3f)
    }

    @Test
    fun neverBelowTheSafetyFloor() {
        // Even an all-quiet enrollment cannot calibrate into the adversarial near-miss band.
        val t = WakeWordCalibration.recommend(listOf(0.16f, 0.17f, 0.18f, 0.19f))
        assertEquals(WakeWordCalibration.SAFETY_FLOOR, t, 0f)
    }

    @Test
    fun neverAboveTheShoutCap() {
        // A loud, clear speaker is never asked to shout even louder.
        val t = WakeWordCalibration.recommend(listOf(0.9f, 0.92f, 0.95f, 0.97f))
        assertEquals(WakeWordCalibration.MAX_THRESHOLD, t, 0f)
    }

    @Test
    fun quantileInterpolatesAndIsRobust() {
        assertEquals(0.2f, WakeWordCalibration.quantile(listOf(0.1f, 0.2f, 0.3f), 0.5f), 1e-6f)
        assertEquals(0.1f, WakeWordCalibration.quantile(listOf(0.1f), 0.9f), 0f)
    }
}
