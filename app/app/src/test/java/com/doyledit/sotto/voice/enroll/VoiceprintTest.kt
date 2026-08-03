// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.enroll

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.math.sqrt

/**
 * The pure vector math behind the voice-match gate (issue #390): averaging enrollment embeddings
 * into a unit voiceprint, and cosine-comparing a detection against it. Getting the normalization
 * wrong would let one loud utterance dominate the average or make the similarity uncomparable, so
 * the invariants are pinned directly.
 */
class VoiceprintTest {
    @Test
    fun theAverageIsAUnitVector() {
        val v = Voiceprint.average(listOf(floatArrayOf(3f, 4f), floatArrayOf(0f, 2f)))

        val magnitude = sqrt(v[0] * v[0] + v[1] * v[1])
        assertEquals(1f, magnitude, 1e-4f)
    }

    @Test
    fun aLoudUtteranceDoesNotDominateTheAverage() {
        // Same direction, wildly different magnitude: normalizing each first makes them equal
        // votes, so the mean points the same way as either one.
        val quiet = floatArrayOf(1f, 1f)
        val loud = floatArrayOf(100f, 100f)
        val average = Voiceprint.average(listOf(quiet, loud))

        assertEquals(1f, Voiceprint.cosineSimilarity(average, quiet), 1e-4f)
    }

    @Test
    fun identicalVectorsAreMaximallySimilar() {
        val a = floatArrayOf(0.2f, -0.5f, 0.8f)

        assertEquals(1f, Voiceprint.cosineSimilarity(a, a), 1e-4f)
    }

    @Test
    fun oppositeVectorsAreMinimallySimilar() {
        val a = floatArrayOf(1f, 2f, 3f)
        val b = floatArrayOf(-1f, -2f, -3f)

        assertEquals(-1f, Voiceprint.cosineSimilarity(a, b), 1e-4f)
    }

    @Test
    fun maxSimilarityPicksTheNearestSetMember() {
        val set = arrayOf(floatArrayOf(1f, 0f, 0f), floatArrayOf(0f, 1f, 0f))
        // A vector near the second member: max-cosine should reflect that near match, not the mean.
        val near = floatArrayOf(0.1f, 0.99f, 0f)

        assertEquals(1f, Voiceprint.maxSimilarity(near, set), 0.05f)
    }

    @Test
    fun maxSimilarityOfAnEmptySetIsZero() {
        assertEquals(0f, Voiceprint.maxSimilarity(floatArrayOf(1f, 0f), emptyArray()), 0f)
    }

    @Test
    fun maxSimilarityReturnsTheTrueMaxEvenWhenNegative() {
        // Every member anti-correlated: the max is a real negative cosine, not floored to 0.
        val set = arrayOf(floatArrayOf(-1f, 0f), floatArrayOf(-0.7f, -0.7f))
        assertEquals(-0.7f, Voiceprint.maxSimilarity(floatArrayOf(1f, 0f), set), 0.05f)
    }

    @Test
    fun aZeroEmbeddingNeverClearsAPositiveThreshold() {
        // An embedding that never computed comes back as zeros; similarity is 0, below any real
        // acceptance threshold, so a missing embedding fails closed rather than matching.
        val enrolled = floatArrayOf(0.6f, 0.8f)

        assertEquals(0f, Voiceprint.cosineSimilarity(FloatArray(2), enrolled), 0f)
    }

    @Test
    fun aClosePairScoresHigherThanADistantPair() {
        val enrolled = Voiceprint.average(listOf(floatArrayOf(1f, 0.9f), floatArrayOf(0.9f, 1f)))
        val sameVoice = Voiceprint.cosineSimilarity(floatArrayOf(0.95f, 0.95f), enrolled)
        val otherVoice = Voiceprint.cosineSimilarity(floatArrayOf(-0.5f, 1f), enrolled)

        assertTrue("the enrolled voice should score higher", sameVoice > otherVoice)
    }
}
