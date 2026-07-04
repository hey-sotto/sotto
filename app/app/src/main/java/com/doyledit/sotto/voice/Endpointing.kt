// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

/**
 * Turns one captured Opus frame into a voice-activity verdict: is there speech in it?
 *
 * This is the seam a real on-device VAD (Silero or WebRTC, the client's choice per
 * docs/specs/audio.md section 4 rule 3) implements. The endpointing and barge-in
 * decision machines in this package consume the verdicts it produces; they never touch
 * raw audio themselves, so the tuning of "natural turns" stays pure and testable while
 * the acoustic model lives behind this one method.
 */
fun interface SpeechDetector {
    /**
     * Whether [frame] (one 20 ms Opus frame) contains speech.
     *
     * Arguments:
     *     frame: A single captured audio frame.
     */
    fun isSpeech(frame: ByteArray): Boolean
}

/**
 * The tunable thresholds that make a turn feel natural, all sourced from
 * docs/specs/audio.md section 4 and the machine-readable `docs/specs/audio-contract.json`
 * `endpointing` block. Durations are in milliseconds; the derived `*Frames` accessors
 * convert to whole 20 ms frames (flooring, so a frame count is a window that fully fits).
 *
 * The contract fixes the trailing-silence default (600 ms) and its 300 to 1200 ms range,
 * the 300 ms pre-roll, the 200 ms minimum speech, and the 30 s cap. The barge-in onset
 * debounce is not fixed by the contract (section 4 rule 6 says only that a confident
 * onset cancels the turn), so [bargeInOnsetMs] is a client tuning knob with a documented
 * default rather than a spec constant.
 *
 * Arguments:
 *     trailingSilenceMs: Continuous trailing silence that ends an utterance.
 *     bargeInOnsetMs: Continuous speech during playback that counts as a confident
 *         barge-in, debouncing a single spurious frame.
 *     preRollMs: Audio kept before speech onset so the first phoneme is never clipped.
 *     minSpeechMs: Least speech an utterance must contain, or it is a false trigger.
 *     maxUtteranceMs: Hard cap after which the utterance endpoints on its own.
 */
data class EndpointingConfig(
    val trailingSilenceMs: Int = DEFAULT_TRAILING_SILENCE_MS,
    val bargeInOnsetMs: Int = DEFAULT_BARGE_IN_ONSET_MS,
    val preRollMs: Int = PRE_ROLL_MS,
    val minSpeechMs: Int = MIN_SPEECH_MS,
    val maxUtteranceMs: Int = MAX_UTTERANCE_MS,
) {
    init {
        require(trailingSilenceMs in TRAILING_SILENCE_RANGE_MS) {
            "trailingSilenceMs must be in $TRAILING_SILENCE_RANGE_MS, was $trailingSilenceMs"
        }
        require(bargeInOnsetMs >= FRAME_DURATION_MS) {
            "bargeInOnsetMs must be at least one frame, was $bargeInOnsetMs"
        }
        require(preRollMs >= 0) { "preRollMs must not be negative, was $preRollMs" }
        require(minSpeechMs >= FRAME_DURATION_MS) {
            "minSpeechMs must be at least one frame, was $minSpeechMs"
        }
        require(maxUtteranceMs >= minSpeechMs) {
            "maxUtteranceMs ($maxUtteranceMs) must be >= minSpeechMs ($minSpeechMs)"
        }
    }

    /** Trailing-silence window as whole frames. */
    val trailingSilenceFrames: Int get() = trailingSilenceMs / FRAME_DURATION_MS

    /** Confident barge-in onset as whole frames. */
    val bargeInOnsetFrames: Int get() = bargeInOnsetMs / FRAME_DURATION_MS

    /** Pre-roll ring-buffer depth in whole frames, for the capture layer to size its buffer. */
    val preRollFrames: Int get() = preRollMs / FRAME_DURATION_MS

    /** Minimum speech an utterance must hold as whole frames. */
    val minSpeechFrames: Int get() = minSpeechMs / FRAME_DURATION_MS

    /** Hard utterance cap as whole frames. */
    val maxUtteranceFrames: Int get() = maxUtteranceMs / FRAME_DURATION_MS

    companion object {
        const val DEFAULT_TRAILING_SILENCE_MS = 600
        const val TRAILING_SILENCE_MIN_MS = 300
        const val TRAILING_SILENCE_MAX_MS = 1200

        /** The contract's configurable trailing-silence window, 300 to 1200 ms inclusive. */
        val TRAILING_SILENCE_RANGE_MS = TRAILING_SILENCE_MIN_MS..TRAILING_SILENCE_MAX_MS

        const val DEFAULT_BARGE_IN_ONSET_MS = 120
        const val PRE_ROLL_MS = 300
        const val MIN_SPEECH_MS = 200
        const val MAX_UTTERANCE_MS = 30_000

        /**
         * Snap a requested trailing-silence value into the contract's 300 to 1200 ms range,
         * so a tuning UI can offer any input without tripping the constructor's `require`.
         *
         * Arguments:
         *     requested: The user-requested trailing-silence window in milliseconds.
         */
        fun clampTrailingSilenceMs(requested: Int): Int = requested.coerceIn(TRAILING_SILENCE_RANGE_MS)
    }
}

/** Why an utterance endpointed. */
enum class EndpointReason {
    /** A continuous trailing-silence window elapsed (the natural end of speech). */
    TrailingSilence,

    /** The 30 s hard cap fired before the speaker stopped. */
    MaxUtterance,
}

/**
 * The decision [UtteranceEndpointer] returns for each frame, driving the capture layer.
 */
sealed interface EndpointSignal {
    /** No speech onset yet: hold the frame in the pre-roll ring buffer, send nothing. */
    data object AwaitingSpeech : EndpointSignal

    /**
     * Speech has begun but has not yet reached the minimum: append the frame to a capture
     * buffer alongside the frozen pre-roll ring, but do not open the uplink. If the turn
     * turns out to be a [FalseTrigger] the buffer is dropped and no request was ever sent,
     * honouring rule 5's "no request sent" (docs/specs/audio.md section 4).
     */
    data object Buffering : EndpointSignal

    /**
     * The utterance has cleared the minimum speech and is streaming: send this frame. On
     * the first [Capturing] after [Buffering] the caller opens the uplink and flushes the
     * pre-roll ring plus the buffered frames, so the onset is neither clipped nor sent early.
     */
    data object Capturing : EndpointSignal

    /** The utterance is complete: close the uplink body and transcribe. */
    data class Complete(val reason: EndpointReason) : EndpointSignal

    /** Onset fired but the utterance never reached the minimum speech: discard, send nothing. */
    data object FalseTrigger : EndpointSignal
}
