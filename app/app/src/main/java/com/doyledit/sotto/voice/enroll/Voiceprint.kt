// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.enroll

import kotlin.math.sqrt

/**
 * The pure vector math behind the optional voice-match gate (issue #390): averaging the
 * enrollment utterances' speaker embeddings into one voiceprint, and cosine-comparing a
 * detection's embedding against it. Framework-free (no sherpa, no audio) so the arithmetic is
 * unit-tested directly.
 *
 * The convention throughout is L2-normalized vectors, so a cosine similarity is a plain dot
 * product and the enrolled voiceprint is the normalized mean of the (normalized) per-utterance
 * embeddings: normalizing each utterance first keeps a single loud or clipped sample from
 * dominating the average by sheer magnitude.
 *
 * A reminder the UI must carry: this is a casual personalization gate, not authentication. A
 * short "Hey Sotto" is little audio for speaker verification, and any such gate is replayable
 * and defeatable by a recording. The per-use tool-consent layer stays the real gate for
 * anything sensitive.
 */
object Voiceprint {
    /**
     * The enrolled voiceprint from a set of per-utterance embeddings: the L2-normalized mean of
     * the individually normalized embeddings.
     *
     * Arguments:
     *     embeddings: One speaker embedding per captured utterance; all the same non-zero length.
     *
     * Returns: the normalized mean embedding.
     */
    fun average(embeddings: List<FloatArray>): FloatArray {
        require(embeddings.isNotEmpty()) { "no embeddings to average" }
        val dim = embeddings.first().size
        val mean = FloatArray(dim)
        for (embedding in embeddings) {
            require(embedding.size == dim) { "embeddings differ in length" }
            val unit = normalize(embedding)
            for (i in 0 until dim) mean[i] += unit[i] / embeddings.size
        }
        return normalize(mean)
    }

    /**
     * The best cosine similarity of [embedding] to any member of an enrolled [set] (issue #390).
     * Set scoring (keep the owner's clean vectors plus augmented variants and take the max) is how
     * "Hey Siri" scores, and unlike averaging into one voiceprint it stays robust in a noisy room
     * without rejecting the owner in a quiet one. An empty set yields 0 (never accepts).
     *
     * Arguments:
     *     embedding: The detection's embedding.
     *     set: The enrolled embeddings (clean utterances plus augmented variants).
     */
    fun maxSimilarity(
        embedding: FloatArray,
        set: Array<FloatArray>,
    ): Float {
        var best = Float.NEGATIVE_INFINITY
        for (member in set) {
            if (member.size != embedding.size) continue
            best = maxOf(best, cosineSimilarity(embedding, member))
        }
        // The true maximum, including a negative one; an empty or all-mismatched set has no member
        // to compare and yields 0 (never clears a positive threshold), as the docs promise.
        return if (best == Float.NEGATIVE_INFINITY) 0f else best
    }

    /**
     * Cosine similarity of two embeddings, in [-1, 1]. A zero-magnitude vector (an embedding
     * that never computed) yields 0, which never clears a positive threshold.
     */
    fun cosineSimilarity(
        a: FloatArray,
        b: FloatArray,
    ): Float {
        require(a.size == b.size) { "embeddings differ in length" }
        var dot = 0f
        var normA = 0f
        var normB = 0f
        for (i in a.indices) {
            dot += a[i] * b[i]
            normA += a[i] * a[i]
            normB += b[i] * b[i]
        }
        val denom = sqrt(normA) * sqrt(normB)
        return if (denom == 0f) 0f else dot / denom
    }

    /** The unit vector in the direction of [v], or [v] itself when it has zero magnitude. */
    private fun normalize(v: FloatArray): FloatArray {
        var norm = 0f
        for (x in v) norm += x * x
        val magnitude = sqrt(norm)
        if (magnitude == 0f) return v.copyOf()
        return FloatArray(v.size) { v[it] / magnitude }
    }
}
