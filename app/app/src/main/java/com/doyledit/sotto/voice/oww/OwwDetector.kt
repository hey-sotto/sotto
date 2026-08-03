// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.oww

/**
 * Turns the openWakeWord classifier's per-hop probability stream into a single detection event.
 * Pure and framework-free so the decision rules are unit-tested without audio or a model.
 *
 * Three rules, all from the openWakeWord contract, guard against spurious fires:
 *   - a warm-up: the first [warmupHops] scores are ignored, because the feature buffer is still
 *     filling with the initial padding and its early scores are meaningless;
 *   - a threshold: a hop counts as "hot" only when its probability is at least [threshold];
 *   - patience: a detection fires only after [patience] consecutive hot hops, which suppresses a
 *     single-frame spike (the thing that makes a naive threshold chatter with false wakes).
 *
 * After a detection the run counter resets, so the caller's own refractory window (the listener's
 * [com.doyledit.sotto.voice.WakeWordListener] refractory) decides when the next one may fire; this
 * class does not itself debounce across the phrase.
 */
class OwwDetector(
    private val threshold: Float = DEFAULT_THRESHOLD,
    private val patience: Int = DEFAULT_PATIENCE,
    private val warmupHops: Int = DEFAULT_WARMUP_HOPS,
) {
    init {
        require(patience >= 1) { "patience must be at least 1" }
        require(warmupHops >= 0) { "warmupHops must not be negative" }
    }

    private var seenHops = 0
    private var consecutiveHot = 0

    /**
     * Fold one classifier probability into the detector.
     *
     * Arguments:
     *     score: the wake probability for this 80 ms hop, in [0, 1].
     *
     * Returns: true exactly on the hop that completes a run of [patience] hot hops (a fresh
     *     detection), false otherwise.
     */
    fun onScore(score: Float): Boolean {
        seenHops++
        if (seenHops <= warmupHops) return false
        consecutiveHot = if (score >= threshold) consecutiveHot + 1 else 0
        val fired = consecutiveHot >= patience
        if (fired) consecutiveHot = 0
        return fired
    }

    /** Forget the warm-up and the current hot run, so a fresh capture starts clean. */
    fun reset() {
        seenHops = 0
        consecutiveHot = 0
    }

    companion object {
        /**
         * Tuned on device against a real mic/room. Across ~30 utterances spanning normal, quiet,
         * loud, far-field, high and low pitch, peaks ran 0.13-0.76; every adversarial near-miss
         * (auto, photo, motto, risotto, even "sotto voce") stayed at or below 0.11. At 0.30, 20 of
         * 21 registered utterances fire (95%), the lone miss being a breathy 0.13, while the
         * near-miss ceiling stays 0.19 below. Per-user enrollment calibration (#390) refines this
         * from the owner's own score distribution.
         */
        const val DEFAULT_THRESHOLD: Float = 0.3f

        /** Consecutive hot hops (each 80 ms) required, so a lone spike does not fire a wake. */
        const val DEFAULT_PATIENCE: Int = 2

        /** Hops ignored while the feature buffer fills (openWakeWord zeroes the first ~5). */
        const val DEFAULT_WARMUP_HOPS: Int = 5
    }
}
