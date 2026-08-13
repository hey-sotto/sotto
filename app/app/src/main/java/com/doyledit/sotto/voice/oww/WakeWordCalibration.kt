// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.oww

/**
 * Turns a set of enrollment utterance peaks (the owner saying "Hey Sotto" a handful of times)
 * into a detection threshold calibrated to that voice, mic, and room (issue #390). This is the
 * "final tuning step" the enrollment doubles as: rather than one baked-in threshold for everyone,
 * each phone learns where the owner's real utterances land.
 *
 * The recommendation is deliberately conservative on both sides:
 *   - it sits a small [MARGIN] below the owner's softer utterances so those still fire, using a
 *     low percentile ([INCLUSIVE_QUANTILE]) rather than the raw minimum so one breathy or clipped
 *     enrollment sample cannot drag the whole threshold down;
 *   - it is floored at [SAFETY_FLOOR], comfortably above the ~0.11 ceiling that adversarial
 *     near-misses ("auto", "photo", even "sotto voce") reached on device, so calibrating never
 *     opens the door to false wakes;
 *   - it is capped at [MAX_THRESHOLD] so a loud, clear speaker is never asked to shout.
 *
 * With too few samples to be meaningful ([MIN_SAMPLES]) it returns the shipped default unchanged.
 */
object WakeWordCalibration {
    /**
     * Recommend a detection threshold from enrollment peaks.
     *
     * Arguments:
     *     peaks: The peak confidence of each enrollment utterance, each in [0, 1].
     *
     * Returns: a threshold in [[SAFETY_FLOOR], [MAX_THRESHOLD]], or [OwwDetector.DEFAULT_THRESHOLD]
     *     when there are fewer than [MIN_SAMPLES] peaks.
     */
    fun recommend(peaks: List<Float>): Float {
        if (peaks.size < MIN_SAMPLES) return OwwDetector.DEFAULT_THRESHOLD
        val inclusive = quantile(peaks, INCLUSIVE_QUANTILE)
        return (inclusive - MARGIN).coerceIn(SAFETY_FLOOR, MAX_THRESHOLD)
    }

    /**
     * The linear-interpolated [q]-quantile of [values] (q in [0, 1]). Pulled out and used by the
     * recommendation so the "ignore one bad sample" behavior is exercised directly in tests.
     */
    fun quantile(
        values: List<Float>,
        q: Float,
    ): Float {
        require(values.isNotEmpty()) { "no values" }
        val sorted = values.sorted()
        if (sorted.size == 1) return sorted[0]
        val position = q.coerceIn(0f, 1f) * (sorted.size - 1)
        val lower = position.toInt()
        val upper = (lower + 1).coerceAtMost(sorted.size - 1)
        val fraction = position - lower
        return sorted[lower] + (sorted[upper] - sorted[lower]) * fraction
    }

    /** Fewest enrollment utterances before a calibration is trusted over the default. */
    const val MIN_SAMPLES: Int = 3

    /** The peak percentile the threshold is placed below, so soft utterances still fire. */
    const val INCLUSIVE_QUANTILE: Float = 0.2f

    /** Headroom below the owner's soft utterances. */
    const val MARGIN: Float = 0.05f

    /** Never below this: it must stay clear of the ~0.11 adversarial near-miss ceiling. */
    const val SAFETY_FLOOR: Float = 0.15f

    /** Never above this: a clear speaker should not have to shout. */
    const val MAX_THRESHOLD: Float = 0.5f
}
