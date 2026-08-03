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

    /** Kept below the owner's own consistency so a genuine utterance still clears the bar. */
    private const val OWNER_SLACK = 0.05f

    private const val STRONG_SEPARATION = 0.35f
    private const val FAIR_SEPARATION = 0.15f

    /**
     * Assess distinctiveness.
     *
     * Arguments:
     *     voiceprint: The enrolled, L2-normalized voiceprint.
     *     enrollmentEmbeddings: The per-utterance embeddings it was averaged from.
     *     references: The bundled reference voices (L2-normalized).
     *
     * Returns: the distinctiveness, or null when there is nothing to compare against.
     */
    fun assess(
        voiceprint: FloatArray,
        enrollmentEmbeddings: List<FloatArray>,
        references: Array<FloatArray>,
    ): VoiceDistinctiveness? {
        val sized = references.filter { it.size == voiceprint.size }
        if (voiceprint.isEmpty() || enrollmentEmbeddings.isEmpty() || sized.isEmpty()) return null

        val referenceScores = FloatArray(sized.size) { cosine(voiceprint, sized[it]) }
        val nearestOther = referenceScores.max()
        val sizedEmbeddings = enrollmentEmbeddings.filter { it.size == voiceprint.size }
        val selfConsistency = leaveOneOutConsistency(sizedEmbeddings, voiceprint)

        // Sit the threshold in the gap between the owner and the nearest other voice, but never
        // above the owner's own consistency (minus slack), so a real utterance still passes.
        val midpoint = (nearestOther + selfConsistency) / 2f
        val threshold = minOf(midpoint, selfConsistency - OWNER_SLACK).coerceIn(MIN_THRESHOLD, MAX_THRESHOLD)
        return build(referenceScores, selfConsistency, threshold)
    }

    /**
     * Rebuild the distinctiveness for the wake-word status screen from a stored voiceprint and the
     * values enrollment already saved, so the chart can be shown again without re-recording.
     *
     * Arguments:
     *     voiceprint: The enrolled, L2-normalized voiceprint (from the vault).
     *     references: The bundled reference voices.
     *     selfConsistency: The consistency enrollment measured and persisted.
     *     threshold: The owner's current acceptance threshold (the cutoff line to draw).
     *
     * Returns: the distinctiveness, or null when there is nothing to compare against.
     */
    fun describe(
        voiceprint: FloatArray,
        references: Array<FloatArray>,
        selfConsistency: Float,
        threshold: Float,
    ): VoiceDistinctiveness? {
        val sized = references.filter { it.size == voiceprint.size }
        if (voiceprint.isEmpty() || sized.isEmpty()) return null
        val referenceScores = FloatArray(sized.size) { cosine(voiceprint, sized[it]) }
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

    /**
     * How closely the owner's utterances agree, estimated leave-one-out: each utterance against the
     * voiceprint of the *others*. Comparing an utterance to a voiceprint it helped build inflates
     * the score, which would set the threshold too high and risk rejecting the owner at runtime;
     * leaving it out estimates where a fresh "Hey Sotto" actually lands.
     */
    private fun leaveOneOutConsistency(
        embeddings: List<FloatArray>,
        voiceprint: FloatArray,
    ): Float {
        if (embeddings.size < 2) return embeddings.firstOrNull()?.let { cosine(it, voiceprint) } ?: 1f
        return embeddings.indices
            .map { i -> cosine(embeddings[i], Voiceprint.average(embeddings.filterIndexed { j, _ -> j != i })) }
            .average()
            .toFloat()
    }

    private fun band(separation: Float): VoiceMatchStrength =
        when {
            separation >= STRONG_SEPARATION -> VoiceMatchStrength.STRONG
            separation >= FAIR_SEPARATION -> VoiceMatchStrength.FAIR
            else -> VoiceMatchStrength.WEAK
        }

    private fun cosine(
        a: FloatArray,
        b: FloatArray,
    ): Float = Voiceprint.cosineSimilarity(a, b)
}
