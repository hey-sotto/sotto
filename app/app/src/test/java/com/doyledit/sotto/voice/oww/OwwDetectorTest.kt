// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.oww

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The pure detection rules over the classifier's probability stream: warm-up, threshold, and the
 * consecutive-hop patience that stops a single spike from firing a wake.
 */
class OwwDetectorTest {
    private fun detector() = OwwDetector(threshold = 0.5f, patience = 2, warmupHops = 3)

    @Test
    fun ignoresScoresDuringWarmup() {
        val d = detector()
        // Three warm-up hops are ignored even at full confidence.
        assertFalse(d.onScore(1f))
        assertFalse(d.onScore(1f))
        assertFalse(d.onScore(1f))
    }

    @Test
    fun firesOnlyAfterPatienceConsecutiveHotHops() {
        val d = detector()
        repeat(3) { d.onScore(0f) } // clear the warm-up
        assertFalse(d.onScore(0.9f)) // 1st hot hop: patience not yet met
        assertTrue(d.onScore(0.9f)) // 2nd consecutive hot hop: fires
    }

    @Test
    fun aColdHopResetsTheHotRun() {
        val d = detector()
        repeat(3) { d.onScore(0f) }
        assertFalse(d.onScore(0.9f)) // 1 hot
        assertFalse(d.onScore(0.1f)) // cold: run resets
        assertFalse(d.onScore(0.9f)) // 1 hot again, not 2
        assertTrue(d.onScore(0.9f)) // now 2 consecutive
    }

    @Test
    fun scoresBelowThresholdNeverFire() {
        val d = detector()
        repeat(3) { d.onScore(0f) }
        assertFalse(d.onScore(0.49f))
        assertFalse(d.onScore(0.49f))
        assertFalse(d.onScore(0.49f))
    }

    @Test
    fun resetRestoresWarmupAndClearsTheRun() {
        val d = detector()
        repeat(3) { d.onScore(0f) }
        d.onScore(0.9f) // 1 hot in flight
        d.reset()
        // After reset the warm-up applies again, so an immediate hot hop is ignored.
        assertFalse(d.onScore(0.9f))
    }

    private fun warmed() = detector().also { d -> repeat(3) { d.onScore(0f) } }

    @Test
    fun aRunThatEndsWithoutFiringReportsItsPeakAsANearMiss() {
        val d = warmed()
        listOf(0.0f, 0.14f, 0.2f, 0.05f).forEach { assertFalse(d.onScore(it)) }
        assertEquals(0.2f, d.takeNearMissPeak()!!, 0f)
        assertNull(d.takeNearMissPeak())
    }

    @Test
    fun aRunThatFiresIsNotANearMissAndKeepsItsPeak() {
        val d = warmed()
        assertFalse(d.onScore(0.7f))
        assertTrue(d.onScore(0.9f))
        assertEquals(0.9f, d.lastRunPeak, 0f)
        d.onScore(0.0f)
        assertNull(d.takeNearMissPeak())
    }

    @Test
    fun aSingleHotHopThatFallsShortOfPatienceIsANearMiss() {
        val d = warmed()
        d.onScore(0.9f)
        d.onScore(0.0f)
        assertEquals(0.9f, d.takeNearMissPeak()!!, 0f)
    }

    @Test
    fun scoresBelowTheNearMissFloorReportNothing() {
        val d = warmed()
        listOf(0.09f, 0.09f, 0.0f).forEach { d.onScore(it) }
        assertNull(d.takeNearMissPeak())
    }

    @Test
    fun nearMissesWithinOneTakeKeepTheLargestPeak() {
        val d = warmed()
        listOf(0.15f, 0.0f, 0.25f, 0.0f).forEach { d.onScore(it) }
        assertEquals(0.25f, d.takeNearMissPeak()!!, 0f)
    }

    @Test
    fun exposesItsThreshold() {
        assertEquals(0.5f, detector().threshold, 0f)
    }
}
