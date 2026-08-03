// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.oww

/**
 * Turns the engine's per-hop score stream (via [OpenWakeWordEngine]'s `onScore` seam) into one
 * peak per spoken utterance during wake-word enrollment (issue #390). It is the streaming
 * counterpart of the offline clustering used to tune the shipped threshold: an utterance is the
 * span where the score stays above [FLOOR], and it closes after [GAP_HOPS] quiet hops; the peak of
 * that span is captured only if it clears [CAPTURE_MIN], so background noise and half-mumbled
 * attempts do not pollute the calibration set (they simply do not count toward progress, and the
 * user is asked to repeat).
 *
 * Pure and framework-free so the clustering rules are unit-tested without audio.
 */
class EnrollmentPeakCollector {
    private val _peaks = mutableListOf<Float>()

    /** The captured utterance peaks so far, oldest first. */
    val peaks: List<Float> get() = _peaks

    /** The peak of the utterance currently being spoken, or 0 when none is in progress. Drives
     * the live graph's in-flight reading. */
    var currentPeak: Float = 0f
        private set

    /** Whether a spoken utterance is in progress right now. */
    var active: Boolean = false
        private set

    private var quietRun = 0
    private var activeHops = 0

    /**
     * Fold one per-hop score into the collector.
     *
     * Arguments:
     *     score: the wake probability for this 80 ms hop, in [0, 1].
     *
     * Returns: the completed utterance's peak on the hop that closes a captured utterance (one
     *     whose peak cleared [CAPTURE_MIN]); null otherwise, including for a below-[CAPTURE_MIN]
     *     utterance that closes but is discarded.
     */
    fun onScore(score: Float): Float? {
        if (score >= FLOOR) {
            active = true
            quietRun = 0
            activeHops++
            if (score > currentPeak) currentPeak = score
            return null
        }
        var captured: Float? = null
        if (active) {
            quietRun++
            if (quietRun >= GAP_HOPS) {
                val peak = currentPeak
                val hops = activeHops
                active = false
                currentPeak = 0f
                quietRun = 0
                activeHops = 0
                // A real "Hey Sotto" holds above the floor for most of its ~0.7 s (many hops); a
                // stray noise blip spans one or two. Requiring a minimum span rejects those
                // transients without a peak-height gate that would penalise a quiet/far speaker
                // (whose whole point is calibration). Peak-vs-threshold tuning stays device work.
                if (peak >= CAPTURE_MIN && hops >= MIN_ACTIVE_HOPS) {
                    _peaks.add(peak)
                    captured = peak
                }
            }
        }
        return captured
    }

    /** Forget everything, so a fresh enrollment starts clean. */
    fun reset() {
        _peaks.clear()
        currentPeak = 0f
        active = false
        quietRun = 0
        activeHops = 0
    }

    companion object {
        /** Above this, a hop is part of an utterance (matches the diagnostic log floor). */
        const val FLOOR: Float = 0.05f

        /** Quiet hops (each ~100 ms) that close an utterance: ~0.3 s, so the capture feels prompt
         * after the word without a single quiet blip mid-phrase closing it early. */
        const val GAP_HOPS: Int = 3

        /** An utterance's peak must clear this to count, so noise and mumbles are ignored. */
        const val CAPTURE_MIN: Float = 0.2f

        /** Hops above [FLOOR] an utterance must span to count (~0.3 s), so a one- or two-hop noise
         * transient is not captured as a phrase. Well under a real "Hey Sotto". */
        const val MIN_ACTIVE_HOPS: Int = 3
    }
}
