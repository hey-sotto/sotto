// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flow

/**
 * A placeholder [AudioFrameSource] that emits silent 20 ms frames at wall-clock pace, so
 * the push-to-talk state machine and screen run before the real `AudioRecord` capture
 * lands. Collecting it "captures" until the collector is cancelled (the button release);
 * each frame is an empty payload, which the stub uplink ignores.
 */
object StubAudioFrameSource : AudioFrameSource {
    private const val FRAME_BYTES = 80

    override fun frames(): Flow<ByteArray> =
        flow {
            while (true) {
                delay(FRAME_DURATION_MS.toLong())
                emit(ByteArray(FRAME_BYTES))
            }
        }
}
