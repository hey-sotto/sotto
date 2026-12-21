// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.macstt

import com.doyledit.sotto.transport.DuplexStream
import com.doyledit.sotto.transport.MacPeer
import com.doyledit.sotto.transport.SidecarConnector
import com.doyledit.sotto.transport.SidecarDataPlane
import com.doyledit.sotto.transport.closeOnCancel
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import java.io.BufferedReader
import java.io.IOException

/**
 * Production [UploadTransport]: one duplex connection to the local sidecar per upload, the shared
 * `hello` and `tunnel.open` handshake of [SidecarDataPlane], then a chunked `POST` to the Mac
 * whose body is written as the microphone produces it. The request carries `Connection: close`,
 * so the answer is read to end-of-stream.
 *
 * [lastSetupMillis] is the duration of the handshake (the sidecar hello plus the dial of the Mac).
 * It is dial and set-up time, never a link round trip, and must not feed the 150 ms session gate
 * of `docs/specs/audio.md` section 12.4: a cold first dial is slow over a good link. A larger
 * value would also make a response timeout longer (up to its 900 ms cap), never shorter. The
 * steady-state figure is [UploadReply.responseLatencyMillis], measured per answer.
 *
 * Arguments:
 *     connector: Opens one duplex connection to the local sidecar per upload.
 *     macPeer: The paired Mac to dial, or null when none is paired.
 *     ioDispatcher: The dispatcher the blocking socket work runs on.
 *     json: The codec for the control handshake frames.
 *     clock: Monotonic milliseconds, for the set-up and response latency measurements.
 */
class TunnelingUploadTransport(
    private val connector: SidecarConnector,
    private val macPeer: () -> MacPeer?,
    private val ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
    private val json: Json = SidecarDataPlane.DEFAULT_JSON,
    private val clock: () -> Long = { System.nanoTime() / NANOS_PER_MILLI },
) : UploadTransport {
    @Volatile
    override var lastSetupMillis: Long? = null
        private set

    override suspend fun open(contentType: String): UploadStream {
        val peer = checkNotNull(macPeer()) { "no paired Mac to upload to" }
        val dataPlane = SidecarDataPlane(peer, json)
        return withContext(ioDispatcher) {
            val connection = connector.open()
            try {
                connection.closeOnCancel {
                    val reader = connection.input.bufferedReader()
                    val started = clock()
                    dataPlane.handshake(reader, connection.output)
                    lastSetupMillis = clock() - started
                    connection.output.write(requestHead(contentType).toByteArray(Charsets.US_ASCII))
                    connection.output.flush()
                    TunnelStream(connection, reader, ioDispatcher, clock)
                }
            } catch (
                @Suppress("TooGenericExceptionCaught") failure: Throwable,
            ) {
                connection.close()
                throw failure
            }
        }
    }

    private class TunnelStream(
        private val connection: DuplexStream,
        private val reader: BufferedReader,
        private val ioDispatcher: CoroutineDispatcher,
        private val clock: () -> Long,
    ) : UploadStream {
        override suspend fun write(chunk: ByteArray) {
            if (chunk.isEmpty()) return
            withContext(ioDispatcher) {
                connection.closeOnCancel {
                    connection.output.write("${chunk.size.toString(HEX)}\r\n".toByteArray(Charsets.US_ASCII))
                    connection.output.write(chunk)
                    connection.output.write(CRLF)
                    connection.output.flush()
                }
            }
        }

        override suspend fun finish(): UploadReply =
            try {
                withContext(ioDispatcher) {
                    connection.closeOnCancel {
                        // After a failed write the terminal chunk cannot go out; the Mac may still have answered early.
                        val bodyEnded =
                            try {
                                connection.output.write(TERMINAL_CHUNK)
                                connection.output.flush()
                                clock()
                            } catch (
                                @Suppress("SwallowedException") broken: IOException,
                            ) {
                                null
                            }
                        readReply(reader, bodyEnded, clock)
                    }
                }
            } finally {
                connection.close()
            }

        override fun abort() = connection.close()
    }

    private companion object {
        const val NANOS_PER_MILLI = 1_000_000L
        const val HEX = 16
        const val PATH = "/v1/audio/transcriptions?language=en&response_format=verbose_json"
        val CRLF = "\r\n".toByteArray(Charsets.US_ASCII)
        val TERMINAL_CHUNK = "0\r\n\r\n".toByteArray(Charsets.US_ASCII)

        fun requestHead(contentType: String): String =
            "POST $PATH HTTP/1.1\r\n" +
                "Host: sotto\r\n" +
                "Accept: application/json\r\n" +
                "Content-Type: $contentType\r\n" +
                "Transfer-Encoding: chunked\r\n" +
                "Connection: close\r\n\r\n"

        fun readReply(
            reader: BufferedReader,
            bodyEnded: Long?,
            clock: () -> Long,
        ): UploadReply {
            val first = reader.read()
            val latency = if (first >= 0 && bodyEnded != null) clock() - bodyEnded else null
            val line = if (first < 0) null else first.toChar() + (reader.readLine() ?: "")
            val status = line?.split(" ")?.getOrNull(1)?.toIntOrNull()
            if (status == null) return UploadReply(UploadReply.NO_STATUS, "")
            var chunked = false
            while (true) {
                val header = reader.readLine()?.lowercase()
                if (header.isNullOrEmpty()) break
                if (header.startsWith("transfer-encoding:") && header.contains("chunked")) chunked = true
            }
            val raw = reader.readText()
            return UploadReply(status, if (chunked) dechunk(raw) else raw, latency)
        }

        /** Strip HTTP chunked-transfer framing (chunk extensions after `;` ignored), keeping the chunk data. */
        fun dechunk(raw: String): String {
            val parts = raw.split("\r\n")
            val body = StringBuilder()
            var i = 0
            while (i + 1 < parts.size) {
                val size = parts[i].substringBefore(';').trim().toIntOrNull(HEX)
                if (size == null || size == 0) break
                body.append(parts[i + 1])
                i += 2
            }
            return body.toString()
        }
    }
}
