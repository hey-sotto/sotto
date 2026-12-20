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
 * [lastRttMillis] is the duration of the handshake (the sidecar hello plus the dial of the Mac).
 * That includes connection set-up, so it over-estimates the link round trip. The response timeout
 * rule (`docs/specs/audio.md` section 12.4) therefore errs toward waiting less and skipping the
 * upload on a slow first dial, never toward waiting longer than its 900 ms cap.
 *
 * Arguments:
 *     connector: Opens one duplex connection to the local sidecar per upload.
 *     macPeer: The paired Mac to dial, or null when none is paired.
 *     ioDispatcher: The dispatcher the blocking socket work runs on.
 *     json: The codec for the control handshake frames.
 *     clock: Monotonic milliseconds, for the RTT measurement.
 */
class TunnelingUploadTransport(
    private val connector: SidecarConnector,
    private val macPeer: () -> MacPeer?,
    private val ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
    private val json: Json = SidecarDataPlane.DEFAULT_JSON,
    private val clock: () -> Long = { System.nanoTime() / NANOS_PER_MILLI },
) : UploadTransport {
    @Volatile
    override var lastRttMillis: Long? = null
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
                    lastRttMillis = clock() - started
                    connection.output.write(requestHead(contentType).toByteArray(Charsets.US_ASCII))
                    connection.output.flush()
                    TunnelStream(connection, reader, ioDispatcher)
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
                        try {
                            connection.output.write(TERMINAL_CHUNK)
                            connection.output.flush()
                        } catch (
                            @Suppress("SwallowedException") broken: IOException,
                        ) {
                            Unit
                        }
                        readReply(reader)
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

        fun readReply(reader: BufferedReader): UploadReply {
            val status = reader.readLine()?.split(" ")?.getOrNull(1)?.toIntOrNull()
            if (status == null) return UploadReply(UploadReply.NO_STATUS, "")
            var chunked = false
            while (true) {
                val header = reader.readLine()?.lowercase()
                if (header.isNullOrEmpty()) break
                if (header.startsWith("transfer-encoding:") && header.contains("chunked")) chunked = true
            }
            val raw = reader.readText()
            return UploadReply(status, if (chunked) dechunk(raw) else raw)
        }

        /** Strip HTTP chunked-transfer framing, keeping the concatenated chunk data. */
        fun dechunk(raw: String): String {
            val parts = raw.split("\r\n")
            val body = StringBuilder()
            var i = 0
            while (i + 1 < parts.size) {
                val size = parts[i].trim().toIntOrNull(HEX)
                if (size == null || size == 0) break
                body.append(parts[i + 1])
                i += 2
            }
            return body.toString()
        }
    }
}
