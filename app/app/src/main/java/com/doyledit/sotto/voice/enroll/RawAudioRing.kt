// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.enroll

/**
 * A fixed-size rolling buffer of raw 16 kHz mono float samples, holding only the most recent
 * [capacity] of them (issue #390). Two callers share it, both keeping to Sotto's "audio is
 * ephemeral" rule (nothing is recorded or persisted, the window rolls forward and is discarded):
 *
 * - the always-listening wake loop, which snapshots the trailing ~1.5 s at a detection so the
 *   speaker-verification gate can re-embed the phrase that just fired;
 * - wake-word enrollment, which snapshots the trailing window when an utterance closes so its
 *   voiceprint embedding is taken from the same audio the score peaked on.
 *
 * Pure and framework-free, so the wrap-around math is unit-tested without a microphone.
 *
 * Arguments:
 *     capacity: How many trailing samples to retain (24 000 is 1.5 s at 16 kHz).
 */
class RawAudioRing(
    private val capacity: Int,
) {
    init {
        require(capacity > 0) { "capacity must be positive" }
    }

    private val buffer = FloatArray(capacity)

    /** Total samples ever appended, so [snapshot] knows whether the ring has filled yet. */
    private var written = 0L

    /** Append a frame, overwriting the oldest samples once the ring is full. */
    fun append(samples: FloatArray) {
        for (sample in samples) {
            buffer[(written % capacity).toInt()] = sample
            written++
        }
    }

    /**
     * The retained samples, oldest first. Fewer than [capacity] until the ring has filled;
     * the full [capacity] (the last 1.5 s) once it has.
     */
    fun snapshot(): FloatArray {
        val size = minOf(written, capacity.toLong()).toInt()
        if (written <= capacity) return buffer.copyOf(size)
        val start = (written % capacity).toInt()
        val out = FloatArray(capacity)
        System.arraycopy(buffer, start, out, 0, capacity - start)
        System.arraycopy(buffer, 0, out, capacity - start, start)
        return out
    }

    /** Forget everything, so a fresh capture starts clean. */
    fun clear() {
        written = 0
    }
}
