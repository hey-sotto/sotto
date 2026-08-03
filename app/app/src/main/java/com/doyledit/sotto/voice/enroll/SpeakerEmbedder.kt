// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.enroll

import android.content.res.AssetManager
import android.util.Log
import com.doyledit.sotto.voice.requireAssets
import com.k2fsa.sherpa.onnx.SpeakerEmbeddingExtractor
import com.k2fsa.sherpa.onnx.SpeakerEmbeddingExtractorConfig

/**
 * Turns ~1 s of 16 kHz mono audio into a speaker embedding for the optional voice-match gate
 * (issue #390). A seam so the enrollment session and the runtime gate are testable with a fake,
 * and so a missing model degrades to "voice match unavailable" rather than a crash.
 */
interface SpeakerEmbedder {
    /**
     * Embed one utterance.
     *
     * Arguments:
     *     samples: 16 kHz mono float audio (the trailing wake window, ~1.5 s).
     *
     * Returns: the speaker embedding, or an empty array if the model produced none.
     */
    fun embed(samples: FloatArray): FloatArray

    /** Release the native model. */
    fun release()

    companion object {
        /** The bundled sherpa speaker-embedding model, alongside the openWakeWord models. */
        const val MODEL_ASSET: String = "oww/speaker_embedding.onnx"

        private const val TAG = "SottoSpeaker"

        /**
         * Build the on-device embedder, or null when the model is not staged. The model is
         * gitignored and fetched (see `scripts/wakeword/README.md`), and voice match is optional,
         * so a build without it must run the wake word unchanged and simply hide the gate rather
         * than fail. sherpa aborts natively on a missing model, so [requireAssets] pre-checks it.
         *
         * Arguments:
         *     assets: The app's asset manager.
         */
        fun fromAssetsOrNull(assets: AssetManager): SpeakerEmbedder? =
            runCatching {
                requireAssets(assets, MODEL_ASSET)
                val config =
                    SpeakerEmbeddingExtractorConfig(
                        model = MODEL_ASSET,
                        numThreads = 1,
                        debug = false,
                        provider = "cpu",
                    )
                SherpaSpeakerEmbedder(SpeakerEmbeddingExtractor(assets, config))
            }.getOrElse {
                Log.i(TAG, "speaker-embedding model unavailable; voice match disabled", it)
                null
            }
    }
}

/**
 * The [SpeakerEmbedder] backed by sherpa-onnx's `SpeakerEmbeddingExtractor` (the shipped AAR's
 * Java API). One stream per utterance: feed the whole window, mark it finished, then compute.
 *
 * Not thread-safe; the enrollment session and the wake loop each drive it from one coroutine.
 */
class SherpaSpeakerEmbedder(
    private val extractor: SpeakerEmbeddingExtractor,
) : SpeakerEmbedder {
    /** The embedding dimension the extractor produces, for a manager or a sanity check. */
    val dim: Int get() = extractor.dim()

    override fun embed(samples: FloatArray): FloatArray {
        val stream = extractor.createStream()
        return try {
            stream.acceptWaveform(samples, SAMPLE_RATE)
            stream.inputFinished()
            if (extractor.isReady(stream)) extractor.compute(stream) else FloatArray(0)
        } finally {
            stream.release()
        }
    }

    override fun release() {
        extractor.release()
    }

    private companion object {
        const val SAMPLE_RATE = 16_000
    }
}
