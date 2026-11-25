// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools.control

import com.doyledit.sotto.transport.DuplexStream
import com.doyledit.sotto.transport.closeOnCancel
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import java.io.Closeable

/**
 * A bidirectional stream of typed [ControlMessage]s (docs/specs/tools.md section 3), one
 * QUIC bidi stream bound to one verified peer. Frames on the stream are ordered; there is
 * no per-message ack. [ToolInvocationHandler] reads and writes against this seam, so the
 * handler is exercised in plain unit tests with an in-memory double while production runs
 * the [FramedControlStream] over the sidecar's raw passthrough.
 */
interface ControlStream : Closeable {
    /**
     * Send one control message as a length-prefixed frame. Concurrent sends from many
     * invocation coroutines are serialized so two frames never interleave on the wire.
     */
    suspend fun send(message: ControlMessage)

    /**
     * Receive the next control message, or null at a clean end of stream (the peer closed
     * between frames). A frame whose `type` this build does not recognize (a
     * forward-compatible future message) is skipped internally and the next frame is read, so
     * null still means a clean end of stream only. A transport fault (an oversized or
     * truncated frame) throws.
     */
    suspend fun receive(): ControlMessage?
}

/**
 * The production [ControlStream]: [ControlFrames] framing plus [ControlCodec] JSON over a
 * raw-passthrough [DuplexStream] to the sidecar. The length prefix rides through the
 * sidecar verbatim, so the Kotlin endpoint sees the exact frames `sidecar/src/appctrl.rs`
 * pins. Reads and writes run on [ioDispatcher] since the socket streams are blocking; a
 * [Mutex] serializes writes so per-invocation sends do not interleave.
 *
 * Arguments:
 *     stream: The raw duplex connection, already flipped to control passthrough.
 *     ioDispatcher: The dispatcher the blocking socket IO runs on.
 */
class FramedControlStream(
    private val stream: DuplexStream,
    private val ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
) : ControlStream {
    private val writeLock = Mutex()

    override suspend fun send(message: ControlMessage) {
        val payload = ControlCodec.encode(message)
        writeLock.withLock {
            withContext(ioDispatcher) { ControlFrames.writeFrame(stream.output, payload) }
        }
    }

    override suspend fun receive(): ControlMessage? =
        withContext(ioDispatcher) {
            // A cancelled receive closes the stream (the read cannot be interrupted).
            stream.closeOnCancel { readMessage() }
        }

    private fun readMessage(): ControlMessage? {
        // Skip a well-formed frame of an unknown future `type` and read the next one, so an
        // unrecognized message never tears the stream down. A null from readFrame is the only
        // clean end of stream; an oversized or truncated frame still throws out of readFrame.
        var message: ControlMessage? = null
        while (message == null) {
            val frame = ControlFrames.readFrame(stream.input) ?: return null
            message = ControlCodec.decodeOrNull(frame)
        }
        return message
    }

    override fun close() = stream.close()
}
