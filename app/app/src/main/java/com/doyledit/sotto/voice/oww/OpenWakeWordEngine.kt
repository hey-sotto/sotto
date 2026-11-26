// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.oww

import com.doyledit.sotto.voice.WakeWordEngine

/**
 * A [WakeWordEngine] built on the openWakeWord front-end plus a phrase-trained classifier,
 * replacing the sherpa open-vocabulary keyword spotter that under-triggered on "Hey Sotto"
 * (its own maintainers rate the English model under 10% recognition). The tensor calls live
 * behind [OwwTensorRuntime]; this class owns the streaming buffer/window math, which is the
 * bug-prone part and is unit-tested with a fake runtime.
 *
 * The streaming contract (all from openWakeWord's `utils.py`/`model.py`):
 *   - 16 kHz mono float audio, stepped in 1280-sample (80 ms) hops.
 *   - Each hop feeds the melspectrogram model 1760 samples (the hop plus 480 samples of
 *     history) and gets 8 frames of 32 mel bins, which are normalized `x / 10 + 2`.
 *   - The mel buffer holds the last 76 frames (760 ms); each hop runs the embedding model on
 *     that window to get one 96-dim vector.
 *   - The feature buffer holds the last 16 embeddings (1.28 s); once full, each hop runs the
 *     classifier to get one probability, which [OwwDetector] turns into a detection.
 *
 * The frame source delivers 1600-sample (100 ms) frames, so [accept] accumulates and drains
 * whole 1280-sample hops, carrying the remainder to the next call.
 *
 * Arguments:
 *     runtime: The three front-end tensor calls (TFLite on device, a fake in tests).
 *     detector: Turns the per-hop probability into a single detection. Defaults to standard tuning.
 *     phrase: The label returned on a detection (the [WakeWordEngine] contract's "spotted phrase").
 *     onScore: Observes every per-hop probability, for on-device threshold calibration from a
 *         user's enrolled utterances and for diagnostics. Defaults to a no-op.
 */
class OpenWakeWordEngine(
    private val runtime: OwwTensorRuntime,
    private val detector: OwwDetector = OwwDetector(),
    private val phrase: String = DEFAULT_PHRASE,
    private val onScore: (Float) -> Unit = {},
) : WakeWordEngine {
    private var detectionPeak: Float? = null

    override val lastDetectionPeak: Float? get() = detectionPeak

    override val threshold: Float get() = detector.threshold

    override fun takeNearMissPeak(): Float? = detector.takeNearMissPeak()

    /** Samples not yet consumed into a whole 1280-sample hop (always fewer than [HOP]). */
    private var remainder = FloatArray(0)

    /** The 480 samples preceding the current hop, prepended to the melspec input for continuity. */
    private var history = FloatArray(MELSPEC_HISTORY)

    /** The last [EMBED_WINDOW] normalized mel frames; seeded with ones like openWakeWord. */
    private val melBuffer = ArrayDeque<FloatArray>(EMBED_WINDOW)

    /** The last [CLASSIFIER_WINDOW] embeddings. */
    private val featureBuffer = ArrayDeque<FloatArray>(CLASSIFIER_WINDOW)

    init {
        seedMelBuffer()
    }

    override fun accept(samples: FloatArray): String? {
        val buffer = if (remainder.isEmpty()) samples else remainder + samples
        var offset = 0
        var detected: String? = null
        while (buffer.size - offset >= HOP) {
            if (step(buffer.copyOfRange(offset, offset + HOP))) detected = phrase
            offset += HOP
        }
        remainder = buffer.copyOfRange(offset, buffer.size)
        return detected
    }

    /** Run one 80 ms hop through melspec -> embedding -> classifier -> detector. */
    private fun step(hop: FloatArray): Boolean {
        val melspecInput = FloatArray(MELSPEC_INPUT)
        history.copyInto(melspecInput, destinationOffset = 0)
        hop.copyInto(melspecInput, destinationOffset = MELSPEC_HISTORY)
        // Carry the last 480 samples of this hop as history for the next one.
        history = hop.copyOfRange(HOP - MELSPEC_HISTORY, HOP)

        val frames = runtime.melspectrogram(melspecInput)
        for (frame in frames) {
            val normalized = FloatArray(frame.size) { frame[it] / 10f + 2f }
            if (melBuffer.size >= EMBED_WINDOW) melBuffer.removeFirst()
            melBuffer.addLast(normalized)
        }

        val embedding = runtime.embedding(melBuffer.toTypedArray())
        if (featureBuffer.size >= CLASSIFIER_WINDOW) featureBuffer.removeFirst()
        featureBuffer.addLast(embedding)

        if (featureBuffer.size < CLASSIFIER_WINDOW) return false
        val score = runtime.classify(featureBuffer.toTypedArray())
        onScore(score)
        val fired = detector.onScore(score)
        if (fired) detectionPeak = detector.lastRunPeak
        return fired
    }

    /** Drop the partial state so a phrase is reported once, and the next capture warms up clean. */
    override fun reset() {
        remainder = FloatArray(0)
        history = FloatArray(MELSPEC_HISTORY)
        featureBuffer.clear()
        melBuffer.clear()
        seedMelBuffer()
        detector.reset()
    }

    override fun close() {
        runtime.close()
    }

    private fun seedMelBuffer() {
        repeat(EMBED_WINDOW) { melBuffer.addLast(FloatArray(MEL_BINS) { 1f }) }
    }

    companion object {
        /** The label a detection reports (the WakeWordEngine "spotted phrase"). */
        const val DEFAULT_PHRASE: String = "Hey Sotto"

        /** Samples per streaming hop: 80 ms at 16 kHz. */
        const val HOP: Int = 1280

        /** Samples of history prepended to each melspec input (3 mel frames of overlap). */
        const val MELSPEC_HISTORY: Int = 480

        /** Samples fed to the melspectrogram model per hop (history + hop). */
        const val MELSPEC_INPUT: Int = HOP + MELSPEC_HISTORY

        /** Mel bins per frame. */
        const val MEL_BINS: Int = 32

        /** Mel frames the embedding model consumes (760 ms). */
        const val EMBED_WINDOW: Int = 76

        /** Embeddings the classifier consumes (1.28 s). */
        const val CLASSIFIER_WINDOW: Int = 16
    }
}
