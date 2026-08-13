// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.enroll

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.Random

/**
 * The on-device enrollment audio augmenter (issue #390): it degrades a captured "Hey Sotto" into a
 * noisy, reverberant variant so the enrolled set matches the owner in more conditions. Pinned:
 * it preserves length, actually changes the signal, keeps the output bounded, is deterministic for
 * a fixed seed (so it is testable), and does not choke on empty input.
 */
class EnrollmentAugmenterTest {
    private fun tone(n: Int): FloatArray = FloatArray(n) { kotlin.math.sin(it * 0.1f) * 0.5f }

    @Test
    fun preservesLengthAndChangesTheSignal() {
        val x = tone(4_000)
        val y = EnrollmentAugmenter(Random(1)).augment(x)

        assertEquals(x.size, y.size)
        val changed = x.indices.any { kotlin.math.abs(x[it] - y[it]) > 1e-3f }
        assertTrue("augmentation should change the signal", changed)
    }

    @Test
    fun outputStaysBounded() {
        val y = EnrollmentAugmenter(Random(2)).augment(tone(4_000))

        var peak = 0f
        for (s in y) peak = maxOf(peak, kotlin.math.abs(s))
        assertTrue("peak within the normalization target", peak <= 0.95f)
        assertFalse("no NaN/Inf", y.any { it.isNaN() || it.isInfinite() })
    }

    @Test
    fun isDeterministicForAFixedSeed() {
        val a = EnrollmentAugmenter(Random(7)).augment(tone(2_000))
        val b = EnrollmentAugmenter(Random(7)).augment(tone(2_000))

        assertTrue((a.indices).all { a[it] == b[it] })
    }

    @Test
    fun emptyInputIsReturnedAsIs() {
        assertEquals(0, EnrollmentAugmenter(Random(3)).augment(FloatArray(0)).size)
    }
}
