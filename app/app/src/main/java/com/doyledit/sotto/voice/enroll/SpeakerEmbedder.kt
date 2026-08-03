// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.enroll

import android.content.res.AssetManager
import android.util.Log
import com.doyledit.sotto.voice.requireAssets
import org.tensorflow.lite.Interpreter
import java.nio.ByteBuffer
import java.nio.ByteOrder
import kotlin.math.sqrt

/**
 * Turns the wake window (~1.5 s of 16 kHz mono audio) into a speaker embedding for the optional
 * voice-match gate (issue #390). A seam so the enrollment session and the runtime gate are testable
 * with a fake, and so a missing model degrades to "voice match unavailable" rather than a crash.
 */
interface SpeakerEmbedder {
    /**
     * Embed one utterance.
     *
     * Arguments:
     *     samples: 16 kHz mono float audio (the trailing wake window, ~1.5 s).
     *
     * Returns: the L2-normalized speaker embedding, or an empty array if none was produced.
     */
    fun embed(samples: FloatArray): FloatArray

    /** Release the native models. */
    fun release()

    companion object {
        /** The trained text-dependent "Hey Sotto" d-vector, alongside the openWakeWord models. */
        const val SPEAKER_MODEL: String = "oww/hey_sotto_speaker.tflite"

        /** The shared openWakeWord mel front-end (also drives the wake detector). */
        const val MELSPEC_MODEL: String = "oww/melspectrogram.tflite"

        private const val TAG = "SottoSpeaker"

        /**
         * Build the on-device embedder, or null when the model is not staged. The model is
         * gitignored and produced by the `scripts/wakeword` pipeline, and voice match is optional,
         * so a build without it runs the wake word unchanged and hides the gate rather than failing.
         *
         * Arguments:
         *     assets: The app's asset manager.
         */
        fun fromAssetsOrNull(assets: AssetManager): SpeakerEmbedder? =
            runCatching {
                requireAssets(assets, SPEAKER_MODEL, MELSPEC_MODEL)
                val options = Interpreter.Options().apply { numThreads = 1 }
                // Build one interpreter at a time and close what was built if a later step throws,
                // so a partial load (a corrupt d-vector model, or the dim read in the embedder init)
                // does not orphan the melspec interpreter.
                val melspec = Interpreter(loadModel(assets, MELSPEC_MODEL), options)
                val dvector =
                    runCatching { Interpreter(loadModel(assets, SPEAKER_MODEL), options) }
                        .getOrElse {
                            melspec.close()
                            throw it
                        }
                runCatching { TfliteSpeakerEmbedder(melspec, dvector) }
                    .getOrElse {
                        melspec.close()
                        dvector.close()
                        throw it
                    }
            }.getOrElse {
                Log.i(TAG, "speaker model unavailable; voice match disabled", it)
                null
            }

        private fun loadModel(
            assets: AssetManager,
            name: String,
        ): ByteBuffer {
            val bytes = assets.open(name).use { it.readBytes() }
            return ByteBuffer.allocateDirect(bytes.size).order(ByteOrder.nativeOrder()).apply {
                put(bytes)
                rewind()
            }
        }
    }
}

/**
 * The [SpeakerEmbedder] backed by TensorFlow Lite: it runs the shared openWakeWord melspectrogram
 * over the wake window (the exact 32-bin front-end the wake detector already streams on-device),
 * places the frames into the fixed window the d-vector was trained on (phrase at the end,
 * silence-padded), and runs the trained "Hey Sotto" text-dependent d-vector.
 *
 * This replaces the earlier text-independent sherpa CAM++ model (30 MB, ~17% EER on a short
 * phrase); a phrase-specialized d-vector reaches single-digit EER at ~1.4 MB (#390).
 *
 * Not thread-safe; the enrollment session and the wake loop each drive it from one coroutine.
 */
class TfliteSpeakerEmbedder(
    private val melspec: Interpreter,
    private val dvector: Interpreter,
) : SpeakerEmbedder {
    private var melSamples = -1

    /** The d-vector dimension the model emits, read from its output tensor. */
    val dim: Int = dvector.getOutputTensor(0).shape().last()

    override fun embed(samples: FloatArray): FloatArray {
        if (samples.size < MIN_SAMPLES) return FloatArray(0)
        if (samples.size != melSamples) {
            melspec.resizeInput(0, intArrayOf(1, samples.size))
            melspec.allocateTensors()
            melSamples = samples.size
        }
        // The melspec emits samples/160 - 3 frames (the STFT hop and context); computed rather
        // than read from the output tensor, whose dynamic shape can report -1 before inference.
        // MIN_SAMPLES already guarantees at least one frame.
        val frames = samples.size / MEL_FRAME_HOP - MEL_FRAME_CONTEXT
        val melOut = Array(1) { Array(1) { Array(frames) { FloatArray(MEL_BINS) } } }
        melspec.run(arrayOf(samples), melOut)
        val window = placeAtEnd(melOut[0][0], frames)
        val out = Array(1) { FloatArray(dim) }
        dvector.run(arrayOf(window), out)
        return normalize(out[0])
    }

    // Match the training/Python placement: the phrase sits at the end of a FIXED-frame window,
    // the lead padded with the silence mel level, and the openWakeWord `x/10 + 2` normalization
    // applied to the model's raw mel (the wake path applies the same).
    private fun placeAtEnd(
        mel: Array<FloatArray>,
        frames: Int,
    ): Array<FloatArray> {
        val window = Array(FIXED_FRAMES) { FloatArray(MEL_BINS) { SILENCE_MEL } }
        val take = minOf(frames, FIXED_FRAMES)
        for (i in 0 until take) {
            val src = mel[frames - take + i]
            val dst = window[FIXED_FRAMES - take + i]
            for (j in 0 until MEL_BINS) dst[j] = src[j] / 10f + 2f
        }
        return window
    }

    private fun normalize(v: FloatArray): FloatArray {
        var norm = 0f
        for (x in v) norm += x * x
        val magnitude = sqrt(norm)
        if (magnitude == 0f) return v
        return FloatArray(v.size) { v[it] / magnitude }
    }

    override fun release() {
        melspec.close()
        dvector.close()
    }

    private companion object {
        const val MEL_BINS = 32

        /** The melspectrogram's STFT hop and the context frames it consumes but does not emit. */
        const val MEL_FRAME_HOP = 160
        const val MEL_FRAME_CONTEXT = 3

        /** Mel frames the d-vector consumes (~1.5 s window). */
        const val FIXED_FRAMES = 147

        /** The silence mel level the training padding used (openWakeWord `x/10 + 2` of quiet). */
        const val SILENCE_MEL = 2.0f

        /** Below this the melspectrogram cannot form a frame; treat as no embedding. */
        const val MIN_SAMPLES = 640
    }
}
