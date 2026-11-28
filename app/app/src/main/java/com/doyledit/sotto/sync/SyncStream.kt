// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.sync

import com.doyledit.sotto.transport.DuplexStream
import com.doyledit.sotto.transport.closeOnCancel
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject
import java.io.Closeable

/**
 * One sync session's bidirectional message stream (docs/specs/sync.md section 2.1): one
 * QUIC bidi stream to the paired Mac, carrying length-prefixed JSON messages. [SyncSession]
 * drives this seam, so the protocol is exercised in plain unit tests with an in-memory
 * double while production runs [FramedSyncStream] over the sidecar's raw passthrough.
 */
interface SyncStream : Closeable {
    /** The phone's own `device_id` on this session: its iroh endpoint id (sync.md 2). */
    val deviceId: String

    /** Send one message as a length-prefixed frame. Concurrent sends are serialized. */
    suspend fun send(message: JsonObject)

    /**
     * Receive the next message, or null at a clean end of stream. A frame that is not a JSON
     * object is a protocol fault and throws; an unknown `type` is left for the session to
     * ignore, so an additive message from a newer peer never tears the link down.
     */
    suspend fun receive(): JsonObject?
}

/** Opens a fresh [SyncStream] to the paired Mac. Throws when there is no Mac to dial. */
fun interface SyncStreamOpener {
    /** Open one stream; the caller closes it when the session ends. */
    suspend fun open(): SyncStream
}

/**
 * The production [SyncStream]: [SyncFrames] framing plus JSON over a raw-passthrough
 * [DuplexStream] to the sidecar. The length prefix rides through the sidecar verbatim, so
 * the Mac sees exactly the frames `orchestrator.sync` pins. Reads and writes run on
 * [ioDispatcher] since the socket streams are blocking, and a [Mutex] serializes writes so
 * a live push never interleaves with a pull.
 *
 * Arguments:
 *     deviceId: This phone's iroh endpoint id, learned from the sidecar `hello`.
 *     stream: The raw duplex connection, already flipped to passthrough on [SYNC_ALPN].
 *     ioDispatcher: The dispatcher the blocking socket IO runs on.
 *     json: The codec for one message.
 */
class FramedSyncStream(
    override val deviceId: String,
    private val stream: DuplexStream,
    private val ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
    private val json: Json = Json { ignoreUnknownKeys = true },
) : SyncStream {
    private val writeLock = Mutex()

    override suspend fun send(message: JsonObject) {
        val payload = json.encodeToString(JsonObject.serializer(), message).toByteArray()
        writeLock.withLock {
            withContext(ioDispatcher) { SyncFrames.writeFrame(stream.output, payload) }
        }
    }

    override suspend fun receive(): JsonObject? =
        withContext(ioDispatcher) {
            // A cancelled receive closes the stream: the read cannot be interrupted, and a
            // half-read frame would leave the stream off its length prefix anyway.
            stream.closeOnCancel {
                val frame = SyncFrames.readFrame(stream.input) ?: return@closeOnCancel null
                json.parseToJsonElement(frame.toString(Charsets.UTF_8)).jsonObject
            }
        }

    override fun close() = stream.close()
}
