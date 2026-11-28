// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import com.doyledit.sotto.voice.enroll.SpeakerEmbedder
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The runtime voice-match gate (issue #390). It admits a detection only when the buffered window
 * embeds close enough to the enrolled voiceprint. The rules that keep it safe rather than
 * annoying: it falls open when no speaker model is staged (voice match is optional), it falls open
 * on an empty or mismatched embedding rather than locking the owner out, and it builds the
 * embedder once on the first detection.
 */
class WakeGateTest {
    private val enrolled = floatArrayOf(1f, 0f)
    private val window = floatArrayOf(0.5f, 0.5f)

    private class FakeEmbedder(private val embedding: FloatArray) : SpeakerEmbedder {
        var embeds = 0
            private set

        override fun embed(samples: FloatArray): FloatArray {
            embeds++
            return embedding
        }

        override fun release() = Unit
    }

    @Test
    fun admitsWhenTheVoiceMatchesTheEnrolledVoiceprint() {
        val gate = SpeakerVerifyingGate(arrayOf(enrolled), threshold = 0.5f) { FakeEmbedder(floatArrayOf(1f, 0f)) }

        assertTrue(gate.allow(window))
    }

    @Test
    fun rejectsWhenTheVoiceIsTooDifferent() {
        val gate = SpeakerVerifyingGate(arrayOf(enrolled), threshold = 0.5f) { FakeEmbedder(floatArrayOf(0f, 1f)) }

        assertFalse(gate.allow(window))
    }

    @Test
    fun fallsOpenWhenNoSpeakerModelIsStaged() {
        val gate = SpeakerVerifyingGate(arrayOf(enrolled), threshold = 0.5f) { null }

        assertTrue(gate.allow(window))
    }

    @Test
    fun fallsOpenOnAnEmptyEmbedding() {
        // A stream that produced nothing must not lock the owner out of their own wake word.
        val gate = SpeakerVerifyingGate(arrayOf(enrolled), threshold = 0.5f) { FakeEmbedder(FloatArray(0)) }

        assertTrue(gate.allow(window))
    }

    @Test
    fun fallsOpenWhenEmbeddingThrows() {
        // A throwing embedder (a TFLite shape mismatch, OOM) must let the wake through, not
        // propagate out of the gate and unwind the whole loop, disabling the wake word.
        val gate =
            SpeakerVerifyingGate(arrayOf(enrolled), threshold = 0.5f) {
                object : SpeakerEmbedder {
                    override fun embed(samples: FloatArray): FloatArray = error("model blew up")

                    override fun release() = Unit
                }
            }

        assertTrue(gate.allow(window))
    }

    @Test
    fun closeReleasesTheEmbedder() {
        var released = false
        val embedder =
            object : SpeakerEmbedder {
                override fun embed(samples: FloatArray): FloatArray = floatArrayOf(1f, 0f)

                override fun release() {
                    released = true
                }
            }
        val gate = SpeakerVerifyingGate(arrayOf(enrolled), threshold = 0.5f) { embedder }

        gate.allow(window) // build the embedder
        gate.close()

        assertTrue(released)
    }

    @Test
    fun buildsTheEmbedderOnceAndReusesIt() {
        var builds = 0
        val embedder = FakeEmbedder(floatArrayOf(1f, 0f))
        val gate =
            SpeakerVerifyingGate(arrayOf(enrolled), threshold = 0.5f) {
                builds++
                embedder
            }

        gate.allow(window)
        gate.allow(window)

        assertEquals(1, builds)
        assertEquals(2, embedder.embeds)
    }

    @Test
    fun exposesTheMatchScoreOfTheLastCheck() {
        val gate = SpeakerVerifyingGate(arrayOf(enrolled), threshold = 0.5f) { FakeEmbedder(floatArrayOf(0f, 1f)) }
        assertNull(gate.lastScore)
        gate.allow(window)
        assertEquals(0f, gate.lastScore!!, 1e-6f)
    }

    @Test
    fun aFallOpenCheckHasNoScore() {
        val gate = SpeakerVerifyingGate(arrayOf(enrolled), threshold = 0.5f) { null }
        gate.allow(window)
        assertNull(gate.lastScore)
    }
}
