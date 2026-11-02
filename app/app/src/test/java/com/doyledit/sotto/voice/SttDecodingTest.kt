// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The decoder settings handed to sherpa (issue #450), including the guards on the two native
 * traps: an empty modeling unit exits the process on the first hotword, and greedy search
 * dereferences a null encoder when given one.
 */
class SttDecodingTest {
    @Test
    fun withTheVocabularyItIsBeamSearchWithHotwords() {
        val decoding = SttDecoding.forVocab("stt-en/bpe.vocab")

        assertEquals("modified_beam_search", decoding.decodingMethod)
        assertEquals(8, decoding.maxActivePaths)
        assertEquals(2.0f, decoding.hotwordsScore)
        assertEquals("bpe", decoding.modelingUnit)
        assertEquals("stt-en/bpe.vocab", decoding.bpeVocab)
        assertTrue(decoding.takesHotwords)
        assertEquals("SET A TIMER/TEXT MOM", decoding.streamHotwords("SET A TIMER/TEXT MOM"))
    }

    @Test
    fun withoutTheVocabularyItIsGreedyAndTakesNoHotwords() {
        val decoding = SttDecoding.forVocab(null)

        assertEquals("greedy_search", decoding.decodingMethod)
        assertFalse(decoding.takesHotwords)
        assertEquals("greedy search dereferences a null encoder", "", decoding.streamHotwords("TEXT MOM"))
    }

    @Test
    fun beamSearchWithoutTheBpeModelingUnitDoesNotConstruct() {
        assertThrows(IllegalArgumentException::class.java) {
            SttDecoding("modified_beam_search", 8, 2.0f, "", "stt-en/bpe.vocab")
        }
        assertThrows(IllegalArgumentException::class.java) {
            SttDecoding("modified_beam_search", 8, 2.0f, "cjkchar", "stt-en/bpe.vocab")
        }
        assertThrows(IllegalArgumentException::class.java) {
            SttDecoding("modified_beam_search", 8, 2.0f, "bpe", "")
        }
    }

    @Test
    fun theRecognizerConfigCarriesTheDecoding() {
        val config = sttRecognizerConfig("stt-en", 16_000, SttDecoding.forVocab("stt-en/bpe.vocab"))

        assertEquals("modified_beam_search", config.decodingMethod)
        assertEquals(8, config.maxActivePaths)
        assertEquals(2.0f, config.hotwordsScore)
        assertEquals("no global hotwords file: they are per stream", "", config.hotwordsFile)
        assertEquals("bpe", config.modelConfig.modelingUnit)
        assertEquals("stt-en/bpe.vocab", config.modelConfig.bpeVocab)
        assertEquals("stt-en/encoder-epoch-99-avg-1.int8.onnx", config.modelConfig.transducer.encoder)
        assertEquals("stt-en/tokens.txt", config.modelConfig.tokens)
        assertEquals("zipformer", config.modelConfig.modelType)
        assertTrue(config.enableEndpoint)
    }

    @Test
    fun theGreedyConfigMatchesTheOriginal() {
        val config = sttRecognizerConfig("stt-en", 16_000, SttDecoding.GREEDY)

        assertEquals("greedy_search", config.decodingMethod)
        assertEquals("", config.modelConfig.bpeVocab)
    }
}
