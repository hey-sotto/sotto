// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.enroll

/** How separable the enrolled voice is from other voices: the enrollment "strength" readout. */
enum class VoiceMatchStrength { WEAK, FAIR, STRONG }

/**
 * What enrollment learned about how distinct the owner's voice is (issue #390), from their
 * voiceprint versus the bundled reference voices. Surfaced honestly at enrollment so the owner
 * knows voice match is personalization, not a lock: a low [separation] means other voices sit
 * close and some may trigger the wake.
 *
 * Arguments:
 *     nearestOther: The highest cosine similarity any reference voice reached against the owner.
 *     selfConsistency: How closely the owner's own enrollment utterances agree (mean cosine to
 *         their voiceprint); high means a stable voiceprint.
 *     separation: [selfConsistency] minus [nearestOther]; the headroom voice match has to work in.
 *     rejectedFraction: The fraction of reference voices the [recommendedThreshold] would reject.
 *     strength: A plain-language band over [separation].
 *     recommendedThreshold: The per-user acceptance similarity, placed in the gap between the
 *         owner and the nearest other voice, biased so the owner is not rejected.
 *     referenceScores: The cosine of the voiceprint to every reference voice, for the chart that
 *         shows the owner sitting apart from the crowd of other voices.
 */
data class VoiceDistinctiveness(
    val nearestOther: Float,
    val selfConsistency: Float,
    val separation: Float,
    val rejectedFraction: Float,
    val strength: VoiceMatchStrength,
    val recommendedThreshold: Float,
    val referenceScores: FloatArray,
) {
    // Array-holding data class: identity-based equals/hashCode is fine here (the value is only
    // read for the chart, never compared), and satisfies the compiler's warning either way.
    override fun equals(other: Any?): Boolean = this === other

    override fun hashCode(): Int = System.identityHashCode(this)
}

/**
 * Computes the [VoiceDistinctiveness] from a voiceprint, the enrollment embeddings it came from,
 * and the reference bank. Pure and framework-free so the banding and threshold placement are
 * unit-tested without a model.
 */
object VoiceDistinctivenessAssessor {
    /** The recommended threshold never sits below this (would accept almost anyone). */
    const val MIN_THRESHOLD: Float = 0.35f

    /** Nor above this (would risk rejecting the owner across sessions). */
    const val MAX_THRESHOLD: Float = 0.7f

    /** The impostor-accept rate the per-user threshold targets against the reference bank. */
    private const val TARGET_FAR = 0.01f

    private const val STRONG_SEPARATION = 0.35f
    private const val FAIR_SEPARATION = 0.15f

    /**
     * Assess distinctiveness for a voiceprint set, and set the per-user threshold.
     *
     * Scoring is max-cosine over the set (the owner's clean utterances plus augmented variants),
     * so a reference voice's score is how close it gets to the *nearest* of the owner's variants.
     * The threshold is placed to admit only about [TARGET_FAR] of the reference voices, which is
     * the operating point validated on real clips; the owner scores far above it.
     *
     * Arguments:
     *     set: The enrolled voiceprint set.
     *     references: The bundled reference voices (L2-normalized).
     *
     * Returns: the distinctiveness, or null when there is nothing to compare against.
     */
    fun assess(
        set: Array<FloatArray>,
        references: Array<FloatArray>,
    ): VoiceDistinctiveness? {
        val dim = set.firstOrNull()?.size ?: 0
        val sized = references.filter { it.size == dim }
        if (dim == 0 || sized.isEmpty()) return null

        val referenceScores = FloatArray(sized.size) { Voiceprint.maxSimilarity(sized[it], set) }
        val selfConsistency = setConsistency(set)
        val threshold = quantile(referenceScores, 1f - TARGET_FAR).coerceIn(MIN_THRESHOLD, MAX_THRESHOLD)
        return build(referenceScores, selfConsistency, threshold)
    }

    /**
     * Rebuild the distinctiveness for the wake-word status screen from a stored voiceprint set and
     * the values enrollment already saved, so the chart can be shown again without re-recording.
     *
     * Arguments:
     *     set: The enrolled voiceprint set (from the vault).
     *     references: The bundled reference voices.
     *     selfConsistency: The consistency enrollment measured and persisted.
     *     threshold: The owner's current acceptance threshold (the cutoff line to draw).
     *
     * Returns: the distinctiveness, or null when there is nothing to compare against.
     */
    fun describe(
        set: Array<FloatArray>,
        references: Array<FloatArray>,
        selfConsistency: Float,
        threshold: Float,
    ): VoiceDistinctiveness? {
        val dim = set.firstOrNull()?.size ?: 0
        val sized = references.filter { it.size == dim }
        if (dim == 0 || sized.isEmpty()) return null
        val referenceScores = FloatArray(sized.size) { Voiceprint.maxSimilarity(sized[it], set) }
        return build(referenceScores, selfConsistency, threshold)
    }

    private fun build(
        referenceScores: FloatArray,
        selfConsistency: Float,
        threshold: Float,
    ): VoiceDistinctiveness {
        val nearestOther = referenceScores.max()
        val rejected = referenceScores.count { it < threshold }.toFloat() / referenceScores.size
        return VoiceDistinctiveness(
            nearestOther = nearestOther,
            selfConsistency = selfConsistency,
            separation = selfConsistency - nearestOther,
            rejectedFraction = rejected,
            strength = band(selfConsistency - nearestOther),
            recommendedThreshold = threshold,
            referenceScores = referenceScores,
        )
    }

    /** How coherent the set is: each member's best match to the others. High means a stable voice. */
    fun setConsistency(set: Array<FloatArray>): Float {
        if (set.size < 2) return 1f
        return set.indices
            .map { i -> Voiceprint.maxSimilarity(set[i], set.filterIndexed { j, _ -> j != i }.toTypedArray()) }
            .average()
            .toFloat()
    }

    private fun quantile(
        values: FloatArray,
        q: Float,
    ): Float {
        if (values.isEmpty()) return MIN_THRESHOLD
        val sorted = values.sorted()
        val pos = q.coerceIn(0f, 1f) * (sorted.size - 1)
        val lo = pos.toInt()
        val hi = (lo + 1).coerceAtMost(sorted.size - 1)
        return sorted[lo] + (sorted[hi] - sorted[lo]) * (pos - lo)
    }

    private fun band(separation: Float): VoiceMatchStrength =
        when {
            separation >= STRONG_SEPARATION -> VoiceMatchStrength.STRONG
            separation >= FAIR_SEPARATION -> VoiceMatchStrength.FAIR
            else -> VoiceMatchStrength.WEAK
        }
}
