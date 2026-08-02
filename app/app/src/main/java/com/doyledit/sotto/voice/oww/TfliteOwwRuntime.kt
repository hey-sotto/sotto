// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.oww

import android.content.res.AssetManager
import org.tensorflow.lite.Interpreter
import java.nio.ByteBuffer
import java.nio.ByteOrder

/**
 * The [OwwTensorRuntime] backed by TensorFlow Lite, running the three openWakeWord graph models
 * from `assets/oww`: the Apache-2.0 melspectrogram and speech-embedding front-end, and the
 * trained "Hey Sotto" classifier. TFLite rather than onnxruntime because sherpa-onnx already
 * bundles its own `libonnxruntime.so` with no Java API, so a second onnxruntime would ship a
 * duplicate native lib; TFLite is a separate runtime that coexists cleanly (issue #288).
 *
 * The model I/O is fixed by the front-end contract (verified against the models on the mini):
 *   - melspectrogram: input `[1, samples]` (resized per call), output `[1, 1, frames, 32]`,
 *     where `frames = samples / 160 - 3` (8 for the 1760-sample input the engine feeds).
 *   - embedding: input `[1, 76, 32, 1]`, output `[1, 1, 1, 96]`.
 *   - classifier: input `[1, 16, 96]`, output `[1, 1]`.
 *
 * Not thread-safe: the wake loop drives it from a single coroutine, one call at a time.
 */
class TfliteOwwRuntime private constructor(
    private val melspec: Interpreter,
    private val embedding: Interpreter,
    private val classifier: Interpreter,
) : OwwTensorRuntime {
    private var melspecSamples = -1

    override fun melspectrogram(samples: FloatArray): Array<FloatArray> {
        // The melspec model takes a dynamic sample count; resize (and reallocate) only when it
        // changes, which in steady state it never does after the first hop.
        if (samples.size != melspecSamples) {
            melspec.resizeInput(0, intArrayOf(1, samples.size))
            melspec.allocateTensors()
            melspecSamples = samples.size
        }
        val frames = samples.size / MEL_FRAME_HOP - MEL_FRAME_CONTEXT
        val output = Array(1) { Array(1) { Array(frames) { FloatArray(OpenWakeWordEngine.MEL_BINS) } } }
        melspec.run(directBufferOf(samples), output)
        return output[0][0] // [frames][32]
    }

    override fun embedding(window: Array<FloatArray>): FloatArray {
        val output = Array(1) { Array(1) { Array(1) { FloatArray(EMBED_DIM) } } }
        embedding.run(directBufferOf(flatten(window)), output)
        return output[0][0][0] // [96]
    }

    override fun classify(features: Array<FloatArray>): Float {
        val output = Array(1) { FloatArray(1) }
        classifier.run(directBufferOf(flatten(features)), output)
        return output[0][0]
    }

    override fun close() {
        melspec.close()
        embedding.close()
        classifier.close()
    }

    /** A native-order direct buffer holding `data`, rewound for the interpreter to read. */
    private fun directBufferOf(data: FloatArray): ByteBuffer {
        val buffer = ByteBuffer.allocateDirect(data.size * Float.SIZE_BYTES).order(ByteOrder.nativeOrder())
        buffer.asFloatBuffer().put(data)
        return buffer // position stays 0; the interpreter reads the whole capacity
    }

    private fun flatten(rows: Array<FloatArray>): FloatArray {
        val out = FloatArray(rows.size * rows[0].size)
        var offset = 0
        for (row in rows) {
            row.copyInto(out, offset)
            offset += row.size
        }
        return out
    }

    companion object {
        /** The speech-embedding dimension (Google `speech_embedding`). */
        const val EMBED_DIM: Int = 96

        /** Samples per mel frame (the STFT hop). */
        private const val MEL_FRAME_HOP: Int = 160

        /** Frames of overlap context the melspec model consumes but does not emit. */
        private const val MEL_FRAME_CONTEXT: Int = 3

        private const val DIR = "oww"
        private const val MELSPEC_MODEL = "melspectrogram.tflite"
        private const val EMBEDDING_MODEL = "embedding_model.tflite"
        private const val CLASSIFIER_MODEL = "hey_sotto.tflite"

        /**
         * Load the three models from `assets/oww`. XNNPACK stays off (the default): these graphs
         * are tiny and run every 80 ms, so the delegate's setup churn is not worth it, and one
         * thread keeps the always-on loop's CPU cost predictable.
         *
         * Arguments:
         *     assets: The app's asset manager.
         */
        fun fromAssets(assets: AssetManager): TfliteOwwRuntime {
            val options = Interpreter.Options().apply { numThreads = 1 }
            return TfliteOwwRuntime(
                melspec = Interpreter(loadModel(assets, MELSPEC_MODEL), options),
                embedding = Interpreter(loadModel(assets, EMBEDDING_MODEL), options),
                classifier = Interpreter(loadModel(assets, CLASSIFIER_MODEL), options),
            )
        }

        /**
         * Read a model into a direct buffer. `assets.open` rather than a memory-mapped file
         * descriptor, so it works whether or not aapt compressed the `.tflite` (a mapped fd
         * throws on a compressed asset); the models are small, so the heap copy is cheap.
         */
        private fun loadModel(
            assets: AssetManager,
            name: String,
        ): ByteBuffer {
            val bytes = assets.open("$DIR/$name").use { it.readBytes() }
            return ByteBuffer.allocateDirect(bytes.size).order(ByteOrder.nativeOrder()).apply {
                put(bytes)
                rewind()
            }
        }
    }
}
