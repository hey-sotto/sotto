// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import com.doyledit.sotto.transport.MacPeer
import com.doyledit.sotto.transport.SidecarConnector
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.withContext
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.add
import kotlinx.serialization.json.boolean
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put
import kotlinx.serialization.json.putJsonArray
import kotlinx.serialization.json.putJsonObject
import java.io.BufferedReader
import java.io.OutputStream

/** A decoded HTTP reply from the Mac: the status code and the full (de-chunked) body. */
internal data class SidecarResponse(val code: Int, val body: String) {
    /** True for a 2xx status. */
    val ok: Boolean get() = code in HTTP_OK_MIN..HTTP_OK_MAX

    private companion object {
        const val HTTP_OK_MIN = 200
        const val HTTP_OK_MAX = 299
    }
}

/**
 * One plain (non-streamed) HTTP request/response over the iroh sidecar tunnel, the same
 * transport [TunnelingChatCompletionsClient] uses. Per call it opens one duplex
 * connection to the local sidecar, performs the `hello` and `tunnel.open` control
 * handshake (NDJSON, transport.md 2.2/2.5) to dial [macPeer], writes the request over
 * the now-raw passthrough, and reads the buffered response. Callers send `Connection:
 * close`, so the body is read to end-of-stream; a chunked body is de-chunked.
 *
 * Arguments:
 *     connector: Opens one duplex connection to the local sidecar per exchange.
 *     macPeer: The paired Mac to dial (its NodeId and optional address).
 *     ioDispatcher: The dispatcher the blocking socket work runs on.
 *     json: The codec for the control handshake frames.
 */
internal class SidecarHttpExchange(
    private val connector: SidecarConnector,
    private val macPeer: MacPeer,
    private val ioDispatcher: CoroutineDispatcher,
    private val json: Json,
) {
    /**
     * Sends one request and returns the decoded response.
     *
     * @param method the HTTP method (GET, POST, PATCH, DELETE).
     * @param path the request target, e.g. `/v1/chats`.
     * @param body the JSON request body, or null for a bodiless request.
     * @return the status and body.
     */
    suspend fun send(
        method: String,
        path: String,
        body: String?,
    ): SidecarResponse =
        withContext(ioDispatcher) {
            connector.open().use { connection ->
                val reader = connection.input.bufferedReader()
                val output = connection.output

                sendControl(output, helloRequest())
                reader.readLine() // hello ok; any handshake fault surfaces as a dropped stream

                sendControl(output, tunnelOpenRequest())
                check(isOk(reader.readLine())) { "the tunnel to the Mac could not be opened" }

                output.write(httpRequest(method, path, body).toByteArray())
                output.flush()
                readResponse(reader)
            }
        }

    private fun readResponse(reader: BufferedReader): SidecarResponse {
        val code = reader.readLine()?.split(" ")?.getOrNull(1)?.toIntOrNull() ?: -1
        var chunked = false
        while (true) {
            val header = reader.readLine()
            if (header.isNullOrEmpty()) break
            if (header.lowercase().let { it.startsWith("transfer-encoding:") && it.contains("chunked") }) {
                chunked = true
            }
        }
        if (code == HTTP_NO_CONTENT) return SidecarResponse(code, "")
        val raw = reader.readText()
        return SidecarResponse(code, if (chunked) dechunk(raw) else raw)
    }

    /** Strip HTTP chunked-transfer framing, keeping only the concatenated chunk data. */
    private fun dechunk(raw: String): String {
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

    private fun sendControl(
        output: OutputStream,
        request: HandshakeFrame,
    ) {
        val line = json.encodeToString(HandshakeFrame.serializer(), request)
        output.write((line + "\n").toByteArray())
        output.flush()
    }

    private fun isOk(line: String?): Boolean =
        line != null &&
            runCatching {
                json.parseToJsonElement(line).jsonObject["ok"]?.jsonPrimitive?.boolean
            }.getOrNull() == true

    private fun helloRequest() =
        HandshakeFrame(
            id = "1",
            method = "hello",
            params =
                buildJsonObject {
                    put("client", "android-app")
                    put("client_version", CLIENT_VERSION)
                    put("protocol_min", PROTOCOL_VERSION)
                    put("protocol_max", PROTOCOL_VERSION)
                },
        )

    private fun tunnelOpenRequest() =
        HandshakeFrame(
            id = "2",
            method = "tunnel.open",
            params =
                buildJsonObject {
                    put("node_id", macPeer.nodeId)
                    put("alpn", DATA_ALPN)
                    if (macPeer.relayUrl != null || macPeer.directAddresses.isNotEmpty()) {
                        putJsonObject("node_addr") {
                            put("node_id", macPeer.nodeId)
                            macPeer.relayUrl?.let { put("relay_url", it) }
                            putJsonArray("direct_addresses") {
                                macPeer.directAddresses.forEach { add(it) }
                            }
                        }
                    }
                },
        )

    private fun httpRequest(
        method: String,
        path: String,
        body: String?,
    ): String =
        buildString {
            append("$method $path HTTP/1.1\r\n")
            append("Host: sotto\r\n")
            append("Accept: application/json\r\n")
            if (body != null) {
                append("Content-Type: application/json\r\n")
                append("Content-Length: ${body.toByteArray().size}\r\n")
            }
            append("Connection: close\r\n\r\n")
            if (body != null) append(body)
        }

    private companion object {
        const val CLIENT_VERSION = "0.3.1"
        const val DATA_ALPN = "sotto/data/1"
        const val PROTOCOL_VERSION = 1
        const val HTTP_NO_CONTENT = 204
        const val HEX = 16
    }
}

@Serializable
private data class HandshakeFrame(val id: String, val method: String, val params: JsonObject)
