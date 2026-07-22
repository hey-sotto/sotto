// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Unit tests for [BargeInDetector], which decides when the user has spoken over a reply
 * so the loop can cut off TTS and start a new turn. The signal is the recognizer's live
 * partial transcript, not raw microphone energy, because during playback the mic also
 * hears the assistant's own voice; a few recognized words are a far cleaner "the human is
 * talking" signal than loudness. The bar is a minimum of real recognized characters so a
 * single stray token or a bit of echo does not interrupt a reply.
 */
class BargeInDetectorTest {
    @Test
    fun doesNotTriggerOnAnEmptyOrBlankPartial() {
        val detector = BargeInDetector()
        assertFalse(detector.isOnset(""))
        assertFalse(detector.isOnset("   "))
    }

    @Test
    fun doesNotTriggerOnPunctuationOrWhitespaceOnly() {
        val detector = BargeInDetector()
        assertFalse(detector.isOnset(" . , ! "))
    }

    @Test
    fun doesNotTriggerOnASingleShortToken() {
        val detector = BargeInDetector(minChars = 6)
        assertFalse(detector.isOnset("ok"))
    }

    @Test
    fun triggersOnceEnoughRealWordsAreRecognized() {
        val detector = BargeInDetector(minChars = 6)
        assertTrue(detector.isOnset("stop please"))
    }

    @Test
    fun countsOnlyLettersAndDigitsTowardTheThreshold() {
        val detector = BargeInDetector(minChars = 6)
        // Five letters spread across punctuation is still below the six-character bar.
        assertFalse(detector.isOnset("h, e. l-l o"))
        assertTrue(detector.isOnset("hello world"))
    }
}
