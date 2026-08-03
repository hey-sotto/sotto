// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.enroll

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.math.sqrt

/**
 * The enrollment "voice match strength" assessment over a voiceprint *set* (issue #390): how
 * distinct the owner is from the reference voices under max-cosine scoring, and the per-user
 * threshold. The rules that matter: a distinct voice reads STRONG and a crowded one WEAK; a
 * reference is scored against the nearest set member (max-cosine); the threshold admits about the
 * target fraction of reference voices; and it degrades to null with nothing to compare against.
 */
class VoiceDistinctivenessAssessorTest {
    private fun unit(vararg xs: Float): FloatArray {
        var norm = 0f
        for (x in xs) norm += x * x
        val mag = sqrt(norm)
        return FloatArray(xs.size) { xs[it] / mag }
    }

    @Test
    fun aVoiceFarFromEveryReferenceReadsStrong() {
        val set = arrayOf(unit(1f, 0f, 0f))
        val refs = arrayOf(unit(0f, 1f, 0f), unit(0f, 0f, 1f), unit(0f, 1f, 1f))

        val d = VoiceDistinctivenessAssessor.assess(set, refs)!!

        assertEquals(VoiceMatchStrength.STRONG, d.strength)
        assertTrue("nearest other should be low", d.nearestOther < 0.2f)
        assertEquals(1f, d.rejectedFraction, 0f)
    }

    @Test
    fun aVoiceCloseToAReferenceReadsWeak() {
        val set = arrayOf(unit(1f, 0f, 0f))
        val refs = arrayOf(unit(0.98f, 0.2f, 0f), unit(0f, 1f, 0f))

        val d = VoiceDistinctivenessAssessor.assess(set, refs)!!

        assertEquals(VoiceMatchStrength.WEAK, d.strength)
        assertTrue("nearest other should be high", d.nearestOther > 0.9f)
    }

    @Test
    fun aReferenceIsScoredAgainstTheNearestSetMember() {
        // Two enrolled variants; a reference near the second must score high (max over the set),
        // which is the whole point of set scoring versus a single averaged centroid.
        val set = arrayOf(unit(1f, 0f, 0f), unit(0f, 1f, 0f))
        val refNearSecond = arrayOf(unit(0.1f, 0.97f, 0f))

        val d = VoiceDistinctivenessAssessor.assess(set, refNearSecond)!!

        assertTrue("max-cosine picks the near variant", d.nearestOther > 0.9f)
    }

    @Test
    fun describeRebuildsFromAStoredSetAndTheGivenThreshold() {
        val set = arrayOf(unit(1f, 0f, 0f), unit(0.95f, 0.1f, 0f))
        val refs = arrayOf(unit(0f, 1f, 0f), unit(0f, 0f, 1f))

        val d = VoiceDistinctivenessAssessor.describe(set, refs, selfConsistency = 0.9f, threshold = 0.6f)!!

        assertEquals(0.6f, d.recommendedThreshold, 0f)
        assertEquals(0.9f, d.selfConsistency, 0f)
        assertEquals(VoiceMatchStrength.STRONG, d.strength)
        assertEquals(2, d.referenceScores.size)
    }

    @Test
    fun setConsistencyIsHighForACoherentVoiceAndLowForAScatteredOne() {
        val coherent = arrayOf(unit(1f, 0.1f, 0f), unit(1f, 0f, 0.1f), unit(0.98f, 0.1f, 0.1f))
        val scattered = arrayOf(unit(1f, 0f, 0f), unit(0f, 1f, 0f), unit(0f, 0f, 1f))

        assertTrue(VoiceDistinctivenessAssessor.setConsistency(coherent) > 0.9f)
        assertTrue(VoiceDistinctivenessAssessor.setConsistency(scattered) < 0.2f)
    }

    @Test
    fun nothingToCompareAgainstIsNull() {
        assertNull(VoiceDistinctivenessAssessor.assess(arrayOf(unit(1f, 0f)), emptyArray()))
        assertNull(VoiceDistinctivenessAssessor.assess(emptyArray(), arrayOf(unit(1f, 0f))))
    }

    @Test
    fun referencesOfADifferentDimAreIgnored() {
        val set = arrayOf(unit(1f, 0f, 0f))
        val refs = arrayOf(unit(0f, 1f), unit(0f, 0f, 1f))

        val d = VoiceDistinctivenessAssessor.assess(set, refs)

        assertTrue(d != null && d.referenceScores.size == 1)
    }
}
