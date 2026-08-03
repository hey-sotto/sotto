// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.enroll

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The enrollment "voice match strength" assessment (issue #390): how distinct the owner's
 * voiceprint is from the reference voices, and the per-user threshold placed in the gap between
 * them. The rules that matter: a distinct voice reads STRONG and a crowded one WEAK; the threshold
 * sits between the owner and the nearest other voice but never above the owner's own consistency
 * (so a genuine utterance still clears it); and it degrades to null with nothing to compare against.
 */
class VoiceDistinctivenessAssessorTest {
    private fun unit(vararg xs: Float): FloatArray {
        var norm = 0f
        for (x in xs) norm += x * x
        val mag = kotlin.math.sqrt(norm)
        return FloatArray(xs.size) { xs[it] / mag }
    }

    @Test
    fun aVoiceFarFromEveryReferenceReadsStrong() {
        val vp = unit(1f, 0f, 0f)
        val refs = arrayOf(unit(0f, 1f, 0f), unit(0f, 0f, 1f), unit(0f, 1f, 1f))

        val d = VoiceDistinctivenessAssessor.assess(vp, listOf(vp), refs)!!

        assertEquals(VoiceMatchStrength.STRONG, d.strength)
        assertTrue("nearest other should be low", d.nearestOther < 0.2f)
        assertEquals(1f, d.rejectedFraction, 0f) // all references rejected at the recommended threshold
    }

    @Test
    fun aVoiceCloseToAReferenceReadsWeak() {
        val vp = unit(1f, 0f, 0f)
        // One reference nearly identical to the owner: little separation.
        val refs = arrayOf(unit(0.98f, 0.2f, 0f), unit(0f, 1f, 0f))

        val d = VoiceDistinctivenessAssessor.assess(vp, listOf(vp), refs)!!

        assertEquals(VoiceMatchStrength.WEAK, d.strength)
        assertTrue("nearest other should be high", d.nearestOther > 0.9f)
    }

    @Test
    fun theThresholdStaysBelowTheOwnersOwnConsistency() {
        // Enrollment utterances scatter a little around the voiceprint; the threshold must not be
        // set so high that the owner's own utterances would fail it.
        val vp = unit(1f, 0f, 0f)
        val enroll = listOf(unit(1f, 0.1f, 0f), unit(1f, 0f, 0.1f), unit(0.95f, 0.1f, 0.1f))
        val refs = arrayOf(unit(0.5f, 0.5f, 0f), unit(0f, 1f, 0f))

        val d = VoiceDistinctivenessAssessor.assess(vp, enroll, refs)!!

        assertTrue("threshold below self-consistency", d.recommendedThreshold <= d.selfConsistency)
        val bounds = VoiceDistinctivenessAssessor.MIN_THRESHOLD..VoiceDistinctivenessAssessor.MAX_THRESHOLD
        assertTrue("threshold within bounds", d.recommendedThreshold in bounds)
    }

    @Test
    fun describeRebuildsFromAStoredVoiceprintAndTheGivenThreshold() {
        // The status screen path: no enrollment embeddings, just the stored voiceprint, the saved
        // self-consistency, and the current threshold (which becomes the cutoff line).
        val vp = unit(1f, 0f, 0f)
        val refs = arrayOf(unit(0f, 1f, 0f), unit(0f, 0f, 1f))

        val d = VoiceDistinctivenessAssessor.describe(vp, refs, selfConsistency = 0.9f, threshold = 0.6f)!!

        assertEquals(0.6f, d.recommendedThreshold, 0f)
        assertEquals(0.9f, d.selfConsistency, 0f)
        assertEquals(VoiceMatchStrength.STRONG, d.strength)
        assertEquals(2, d.referenceScores.size)
    }

    @Test
    fun selfConsistencyIsLeaveOneOutNotInflatedBySelfInclusion() {
        // Utterances that genuinely vary: comparing each to a voiceprint that includes it would
        // read near 1.0; leave-one-out reflects the real spread, so the threshold is not set too high.
        val vp = unit(1f, 0f, 0f)
        val enroll =
            listOf(unit(1f, 0.3f, 0f), unit(1f, 0f, 0.3f), unit(0.8f, 0.3f, 0.3f), unit(1f, 0.2f, 0.1f))
        val refs = arrayOf(unit(0f, 1f, 0f))

        val d = VoiceDistinctivenessAssessor.assess(vp, enroll, refs)!!

        assertTrue("self-consistency should reflect real spread", d.selfConsistency < 0.999f)
        assertTrue("threshold stays below self-consistency", d.recommendedThreshold <= d.selfConsistency)
    }

    @Test
    fun nothingToCompareAgainstIsNull() {
        val vp = unit(1f, 0f)
        assertNull(VoiceDistinctivenessAssessor.assess(vp, listOf(vp), emptyArray()))
        assertNull(VoiceDistinctivenessAssessor.assess(FloatArray(0), listOf(vp), arrayOf(vp)))
    }

    @Test
    fun referencesOfADifferentDimAreIgnored() {
        val vp = unit(1f, 0f, 0f)
        // A stale reference bank from a different model (wrong dim) must not crash or count.
        val refs = arrayOf(unit(0f, 1f), unit(0f, 0f, 1f))

        val d = VoiceDistinctivenessAssessor.assess(vp, listOf(vp), refs)

        assertTrue(d != null && d.nearestOther < 0.2f)
    }
}
