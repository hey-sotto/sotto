// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.enroll

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * The rolling raw-audio buffer behind the voice-match window (issue #390): it retains only the
 * most recent samples and discards the rest, matching Sotto's "audio is ephemeral" rule. The
 * wrap-around is where a bug would hide (a snapshot out of order, or stale samples), so it is
 * pinned across the fill boundary.
 */
class RawAudioRingTest {
    @Test
    fun beforeItFillsTheSnapshotIsEverythingAppended() {
        val ring = RawAudioRing(capacity = 4)
        ring.append(floatArrayOf(1f, 2f))

        assertArrayEquals(floatArrayOf(1f, 2f), ring.snapshot(), 0f)
    }

    @Test
    fun onceFullItKeepsOnlyTheMostRecentSamplesInOrder() {
        val ring = RawAudioRing(capacity = 4)
        ring.append(floatArrayOf(1f, 2f, 3f))
        ring.append(floatArrayOf(4f, 5f))

        // 1 was pushed out; the window is the last four, oldest first.
        assertArrayEquals(floatArrayOf(2f, 3f, 4f, 5f), ring.snapshot(), 0f)
    }

    @Test
    fun theSnapshotStaysCorrectAfterMultipleWraps() {
        val ring = RawAudioRing(capacity = 3)
        for (i in 1..10) ring.append(floatArrayOf(i.toFloat()))

        assertArrayEquals(floatArrayOf(8f, 9f, 10f), ring.snapshot(), 0f)
    }

    @Test
    fun clearForgetsEverything() {
        val ring = RawAudioRing(capacity = 3)
        ring.append(floatArrayOf(1f, 2f, 3f))

        ring.clear()

        assertEquals(0, ring.snapshot().size)
    }
}
