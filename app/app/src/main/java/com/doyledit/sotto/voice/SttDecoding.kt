// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import com.k2fsa.sherpa.onnx.EndpointConfig
import com.k2fsa.sherpa.onnx.FeatureConfig
import com.k2fsa.sherpa.onnx.OnlineModelConfig
import com.k2fsa.sherpa.onnx.OnlineRecognizerConfig
import com.k2fsa.sherpa.onnx.OnlineTransducerModelConfig

/**
 * How the dictation recognizer decodes (issue #450), kept apart from [OnDeviceDictation] so the
 * settings handed to sherpa are unit-tested.
 *
 * With the model's `bpe.vocab` present it runs modified beam search with 8 active paths and a
 * default hotword score of 2.0, which is what lets each capture boost command phrases and
 * contact names (measured: command and name both right 27% greedy, 89% this way). Without the
 * vocabulary it falls back to greedy search and takes no hotwords.
 *
 * Three sherpa-onnx 1.13.3 traps are enforced here rather than remembered:
 *
 * - Hotwords need `modelingUnit = "bpe"`. sherpa's Kotlin default is `""`, and encoding a hotword
 *   with that calls `SHERPA_ONNX_EXIT`, killing the app on the first capture, so a beam
 *   configuration without it does not construct.
 * - Greedy search never builds the BPE encoder, so a hotword string there dereferences null.
 *   [streamHotwords] returns an empty string unless the method takes hotwords.
 * - Hotwords must be uppercase; that is [com.doyledit.sotto.voice.bias.HotwordPhrases]' job.
 *
 * Arguments:
 *     decodingMethod: `modified_beam_search` or `greedy_search`.
 *     maxActivePaths: Beam width (ignored by greedy search).
 *     hotwordsScore: The boost for a hotword phrase with no score of its own.
 *     modelingUnit: The hotword encoding unit; must be `bpe` for beam search.
 *     bpeVocab: The asset path of the model's `bpe.vocab`; required for beam search.
 */
internal data class SttDecoding(
    val decodingMethod: String,
    val maxActivePaths: Int,
    val hotwordsScore: Float,
    val modelingUnit: String,
    val bpeVocab: String,
) {
    init {
        if (decodingMethod == BEAM_SEARCH) {
            require(modelingUnit == BPE) {
                "modified beam search needs modelingUnit \"bpe\": " +
                    "sherpa exits the process on the first hotword otherwise"
            }
            require(bpeVocab.isNotBlank()) { "modified beam search needs the model's bpe.vocab to encode hotwords" }
        }
    }

    /** Whether streams take a hotword string. */
    val takesHotwords: Boolean get() = decodingMethod == BEAM_SEARCH

    /**
     * The hotword string to create a stream with: [hotwords] under beam search, and always empty
     * under greedy search, where sherpa would dereference a null encoder.
     */
    fun streamHotwords(hotwords: String): String = if (takesHotwords) hotwords else ""

    companion object {
        const val BEAM_SEARCH: String = "modified_beam_search"
        const val GREEDY_SEARCH: String = "greedy_search"
        const val BPE: String = "bpe"

        /** Beam width: the largest single gain once hotwords are on, for about a fifth more CPU. */
        const val BEAM_PATHS: Int = 8

        /** The default hotword boost. 3.0 was slightly more accurate but doubled the insertions. */
        const val HOTWORD_SCORE: Float = 2.0f

        /** Greedy search, no hotwords: the configuration before #450, and the fallback. */
        val GREEDY: SttDecoding = SttDecoding(GREEDY_SEARCH, 4, 1.5f, "", "")

        /**
         * Beam search with hotwords when [bpeVocab] (an asset path) is present, greedy otherwise.
         *
         * Arguments:
         *     bpeVocab: The model's `bpe.vocab` asset path, or null when it is not bundled.
         */
        fun forVocab(bpeVocab: String?): SttDecoding =
            if (bpeVocab == null) GREEDY else SttDecoding(BEAM_SEARCH, BEAM_PATHS, HOTWORD_SCORE, BPE, bpeVocab)
    }
}

/**
 * The full recognizer configuration for the streaming zipformer, with [decoding] applied.
 *
 * Arguments:
 *     dir: The model's asset directory.
 *     sampleRate: The capture sample rate.
 *     decoding: How to decode.
 */
internal fun sttRecognizerConfig(
    dir: String,
    sampleRate: Int,
    decoding: SttDecoding,
): OnlineRecognizerConfig {
    val model =
        OnlineModelConfig(
            transducer =
                OnlineTransducerModelConfig(
                    encoder = "$dir/encoder-epoch-99-avg-1.int8.onnx",
                    decoder = "$dir/decoder-epoch-99-avg-1.int8.onnx",
                    joiner = "$dir/joiner-epoch-99-avg-1.int8.onnx",
                ),
            tokens = "$dir/tokens.txt",
            numThreads = 4,
            modelType = "zipformer",
            modelingUnit = decoding.modelingUnit,
            bpeVocab = decoding.bpeVocab,
        )
    return OnlineRecognizerConfig(
        featConfig = FeatureConfig(sampleRate = sampleRate, featureDim = 80),
        modelConfig = model,
        endpointConfig = EndpointConfig(),
        enableEndpoint = true,
        decodingMethod = decoding.decodingMethod,
        maxActivePaths = decoding.maxActivePaths,
        hotwordsScore = decoding.hotwordsScore,
    )
}
