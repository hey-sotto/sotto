// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.count

/**
 * A placeholder [AudioUploadClient] that drains the frame stream (so capture ends on
 * release exactly as the real uplink would) and returns a canned transcript, letting the
 * push-to-talk loop run before the real `POST /v1/audio/transcriptions` through the iroh
 * sidecar exists. Swapping in the real client changes nothing upstream.
 */
object StubAudioUploadClient : AudioUploadClient {
    override suspend fun transcribe(frames: Flow<ByteArray>): Transcript {
        val frameCount = frames.count()
        return Transcript(
            text = "This is a placeholder transcript.",
            language = "en",
            durationSeconds = frameCount * FRAME_DURATION_MS / 1000.0,
        )
    }
}
