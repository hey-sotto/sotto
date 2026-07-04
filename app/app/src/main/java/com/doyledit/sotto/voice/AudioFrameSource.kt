// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import kotlinx.coroutines.flow.Flow

/**
 * Source of live microphone audio, one encoded Opus frame at a time.
 *
 * The capture state machine depends only on this narrow interface, not on the Android
 * audio stack. The real implementation drives `AudioRecord` at 16 kHz mono and a
 * `MediaCodec` Opus encoder to produce 20 ms frames in the uplink format
 * (docs/specs/audio.md section 3.1); it needs a device and so lands as a
 * `test:instrumented` follow-up. Tests and the pre-hardware build supply a fake or the
 * [StubAudioFrameSource].
 *
 * The returned flow is cold and lives for exactly one capture: collecting it starts the
 * microphone, and cancelling the collector stops it. Each emission is one 20 ms Opus
 * frame, so the frame count is the capture duration in 20 ms units.
 */
fun interface AudioFrameSource {
    /**
     * Opens the microphone and streams captured Opus frames until the collector is
     * cancelled.
     *
     * Returns:
     *     A cold flow of 20 ms Opus frames, live as captured.
     */
    fun frames(): Flow<ByteArray>
}
