// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Unit tests for [StreamingSpeechSegmenter], the piece that lets TTS speak a reply
 * sentence by sentence while the model is still generating. The two invariants that
 * matter: it never hands out the still-growing tail early (so no half sentence is
 * spoken), and the full sequence of chunks it emits over a turn is exactly what the
 * one-shot [SpeechChunking.splitChunks] would produce on the finished reply.
 */
class StreamingSpeechSegmenterTest {
    @Test
    fun withholdsTheStillGrowingTailUntilASentenceBoundaryFollows() {
        val segmenter = StreamingSpeechSegmenter()
        // No terminal punctuation yet: nothing is safe to speak.
        assertEquals(emptyList<String>(), segmenter.accept("Your ten"))
        assertEquals(emptyList<String>(), segmenter.accept("Your ten minute"))
        // A full sentence plus the start of the next: the first is now closed, the
        // second is still the open tail and is withheld.
        assertEquals(listOf("Your ten minute timer is set."), segmenter.accept("Your ten minute timer is set. And"))
        assertEquals(emptyList<String>(), segmenter.accept("Your ten minute timer is set. And I"))
    }

    @Test
    fun doesNotEmitAFinishedSentenceUntilTextFollowsIt() {
        val segmenter = StreamingSpeechSegmenter()
        // A trailing period with nothing after it could still be a decimal or mid-token,
        // so the sentence is only closed once following text is observed.
        assertEquals(emptyList<String>(), segmenter.accept("Hello there."))
        assertEquals(listOf("Hello there."), segmenter.accept("Hello there. Ready"))
    }

    @Test
    fun flushEmitsTheFinalSentenceTail() {
        val segmenter = StreamingSpeechSegmenter()
        assertEquals(listOf("First one."), segmenter.accept("First one. Second"))
        assertEquals(listOf("Second one."), segmenter.flush("First one. Second one."))
    }

    @Test
    fun emitsSeveralClosedSentencesAtOnceWhenTheyArriveTogether() {
        val segmenter = StreamingSpeechSegmenter()
        val fresh = segmenter.accept("One. Two. Three. Four")
        assertEquals(listOf("One.", "Two.", "Three."), fresh)
    }

    @Test
    fun emitsNothingForABlankStream() {
        val segmenter = StreamingSpeechSegmenter()
        assertEquals(emptyList<String>(), segmenter.accept(""))
        assertEquals(emptyList<String>(), segmenter.accept("   "))
        assertEquals(emptyList<String>(), segmenter.flush(""))
    }

    @Test
    fun stripsMarkdownAndSpokenNoiseFromEmittedChunks() {
        val segmenter = StreamingSpeechSegmenter()
        val fresh = segmenter.accept("**Bold** point. Next")
        assertEquals(listOf("Bold point."), fresh)
    }

    @Test
    fun theWholeStreamReproducesTheOneShotChunking() {
        val reply =
            "Sure, I can do that. Your ten minute timer is set, " +
                "and I will let you know when it rings. Anything else?"
        // Feed the reply one word at a time, the way tokens arrive.
        val words = reply.split(" ")
        val segmenter = StreamingSpeechSegmenter()
        val streamed = mutableListOf<String>()
        val builder = StringBuilder()
        for (word in words) {
            if (builder.isNotEmpty()) builder.append(' ')
            builder.append(word)
            streamed += segmenter.accept(builder.toString())
        }
        streamed += segmenter.flush(reply)

        val oneShot = SpeechChunking.splitChunks(SpeechChunking.normalize(reply))
        assertEquals(oneShot, streamed)
        assertTrue("stream should have emitted something before the end", streamed.size >= 2)
    }
}
