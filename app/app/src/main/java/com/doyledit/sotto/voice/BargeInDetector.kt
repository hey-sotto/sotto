// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

/**
 * Watches the live microphone while TTS is playing and fires when the user talks over it.
 * This is barge-in from docs/specs/audio.md section 4 rule 6: the client keeps VAD live
 * during the downlink and, on a confident speech onset, aborts the in-flight audio and
 * begins a new turn. Contract version 1 models barge-in as "cancel current turn, begin
 * next," not full-duplex overlap, so this detector only has to answer one question: has
 * the user confidently started speaking?
 *
 * Confidence is a short run of consecutive speech frames ([EndpointingConfig.bargeInOnsetFrames]),
 * which debounces a single spurious frame (a cough, a click, or the phone's own speaker
 * leaking into the mic) so playback is not torn down by noise. A silence frame resets the
 * run. Once fired, the detector latches until [reset]: barge-in happens once per turn.
 *
 * Arguments:
 *     config: The tunable endpointing thresholds; only the barge-in onset is read.
 *     detector: The voice-activity detector run over each frame.
 */
class BargeInDetector(
    private val config: EndpointingConfig,
    private val detector: SpeechDetector,
) {
    private var consecutiveSpeechFrames = 0
    private var triggered = false

    /** Whether a confident barge-in has already fired this turn. */
    val isTriggered: Boolean get() = triggered

    /**
     * Fold one frame captured during playback into the barge-in decision, returning whether
     * a confident barge-in has now fired (latched true until [reset]).
     *
     * Arguments:
     *     frame: The next 20 ms frame captured while TTS plays.
     */
    fun onFrame(frame: ByteArray): Boolean {
        if (triggered) return true
        consecutiveSpeechFrames = if (detector.isSpeech(frame)) consecutiveSpeechFrames + 1 else 0
        triggered = consecutiveSpeechFrames >= config.bargeInOnsetFrames
        return triggered
    }

    /** Ready the detector to watch the next turn's playback. */
    fun reset() {
        consecutiveSpeechFrames = 0
        triggered = false
    }
}
