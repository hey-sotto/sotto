// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import kotlinx.coroutines.flow.Flow

/**
 * Streams a captured utterance to the Mac and returns its transcript.
 *
 * The capture state machine depends only on this narrow interface, not on the
 * transport. The real implementation opens a chunked `POST /v1/audio/transcriptions`
 * with `Content-Type: audio/ogg; codecs=opus` through the iroh sidecar and writes each
 * frame to the request body as it arrives (docs/specs/audio.md section 5.1, Mode A),
 * so the uplink is live rather than buffered. Tests supply a fake; the pre-transport
 * build uses [StubAudioUploadClient].
 *
 * The [frames] flow is consumed live: the request body stays open as long as the flow
 * emits, and the flow completing is the end-of-utterance signal (there is no separate
 * "done" message, docs/specs/audio.md section 4). The call returns once the server has
 * transcribed the closed body.
 */
fun interface AudioUploadClient {
    /**
     * Uploads the live frame stream and awaits the transcript.
     *
     * Arguments:
     *     frames: The live Opus frames of one utterance; completion closes the body.
     *
     * Returns:
     *     The transcript of the uploaded audio.
     */
    suspend fun transcribe(frames: Flow<ByteArray>): Transcript
}
