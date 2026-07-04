// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

/**
 * Decides when a hands-free utterance has ended, so the capture layer can close the
 * uplink body without the button-owned endpointing that [PushToTalkViewModel] uses.
 * This is the voice-activity path from docs/specs/audio.md section 4: the phone owns
 * endpointing, and the end of the utterance is the end of the uplink request body.
 *
 * Feed it one frame per 20 ms. It runs the [SpeechDetector] to get a speech verdict and
 * returns an [EndpointSignal]:
 *
 *   - Before onset, [EndpointSignal.AwaitingSpeech]: the caller holds the frame in a
 *     [EndpointingConfig.preRollFrames]-deep ring buffer so the first phoneme survives.
 *   - From the first speech frame until the utterance has held [EndpointingConfig.minSpeechFrames]
 *     of speech, [EndpointSignal.Buffering]: the caller buffers frames but does not open the
 *     uplink, so a blip that never clears the minimum sends nothing (rule 5, "no request sent").
 *   - Once the minimum is cleared, [EndpointSignal.Capturing]: on that first transition the
 *     caller opens the uplink and flushes the pre-roll ring plus the buffered frames, then
 *     streams every later frame (speech and the in-utterance pauses alike, which DTX
 *     compresses) live.
 *   - After [EndpointingConfig.trailingSilenceFrames] of continuous silence, or on the
 *     [EndpointingConfig.maxUtteranceFrames] cap, [EndpointSignal.Complete] with the
 *     reason. The trailing silence up to that moment was already streamed as
 *     [EndpointSignal.Capturing], matching the spec's "send the trailing silence frames
 *     it observed, then close the body."
 *   - If the utterance endpoints without ever reaching [EndpointingConfig.minSpeechFrames]
 *     of speech, [EndpointSignal.FalseTrigger]: a spurious blip, discarded with no request.
 *
 * Complete and FalseTrigger are terminal: every later frame returns the same signal until
 * [reset]. One instance drives one turn; [reset] readies it for the next.
 *
 * Arguments:
 *     config: The tunable endpointing thresholds.
 *     detector: The voice-activity detector run over each frame.
 */
class UtteranceEndpointer(
    private val config: EndpointingConfig,
    private val detector: SpeechDetector,
) {
    private var active = false
    private var confirmed = false
    private var speechFrames = 0
    private var trailingSilenceFrames = 0
    private var activeFrames = 0
    private var terminalSignal: EndpointSignal? = null

    /**
     * Fold one captured frame into the endpointing decision.
     *
     * Arguments:
     *     frame: The next 20 ms captured frame.
     */
    fun onFrame(frame: ByteArray): EndpointSignal {
        terminalSignal?.let { return it }
        val speech = detector.isSpeech(frame)
        val signal = if (active) advance(speech) else begin(speech)
        if (signal is EndpointSignal.Complete || signal is EndpointSignal.FalseTrigger) {
            terminalSignal = signal
        }
        return signal
    }

    /** Ready the endpointer to drive a fresh turn. */
    fun reset() {
        active = false
        confirmed = false
        speechFrames = 0
        trailingSilenceFrames = 0
        activeFrames = 0
        terminalSignal = null
    }

    private fun begin(speech: Boolean): EndpointSignal =
        if (!speech) {
            EndpointSignal.AwaitingSpeech
        } else {
            active = true
            speechFrames = 1
            trailingSilenceFrames = 0
            activeFrames = 1
            confirmed = speechFrames >= config.minSpeechFrames
            captureSignal()
        }

    private fun advance(speech: Boolean): EndpointSignal {
        activeFrames++
        if (speech) {
            speechFrames++
            trailingSilenceFrames = 0
        } else {
            trailingSilenceFrames++
        }
        confirmed = confirmed || speechFrames >= config.minSpeechFrames
        return when {
            activeFrames >= config.maxUtteranceFrames -> endpoint(EndpointReason.MaxUtterance)
            trailingSilenceFrames >= config.trailingSilenceFrames -> endpoint(EndpointReason.TrailingSilence)
            else -> captureSignal()
        }
    }

    /** While the utterance runs: stream once the minimum speech is cleared, else keep buffering. */
    private fun captureSignal(): EndpointSignal = if (confirmed) EndpointSignal.Capturing else EndpointSignal.Buffering

    private fun endpoint(reason: EndpointReason): EndpointSignal =
        if (confirmed) EndpointSignal.Complete(reason) else EndpointSignal.FalseTrigger
}
