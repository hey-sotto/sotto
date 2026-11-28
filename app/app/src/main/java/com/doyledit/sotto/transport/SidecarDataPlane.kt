// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.transport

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

/**
 * The handshake and HTTP framing every tunneling data-plane client shares.
 *
 * Each such client opens one duplex connection to the local sidecar, greets it and dials
 * the paired Mac (NDJSON control, docs/specs/transport.md 2.2 and 2.5), and only then
 * writes HTTP over the now-raw passthrough. That preamble is identical for every client,
 * so it lives here once rather than being copied per endpoint: the model-management client
 * and the tool-policy write-through both drive it.
 *
 * Only the wire preamble belongs here. Reading and decoding a response body stays with the
 * client, because the shapes differ (a bounded JSON body, a newline-delimited progress
 * stream, an SSE token stream).
 *
 * @property macPeer the paired Mac to dial (its NodeId and optional address hints).
 * @property json the codec for the control frames.
 */
class SidecarDataPlane(
    private val macPeer: MacPeer,
    private val json: Json = DEFAULT_JSON,
) {
    /**
     * Greet the sidecar and open the tunnel, leaving the connection in raw passthrough.
     *
     * @param reader the connection's reader, positioned at the first control reply.
     * @param output the connection's output stream.
     * @throws IllegalStateException when the Mac could not be dialed.
     */
    fun handshake(
        reader: BufferedReader,
        output: OutputStream,
    ) {
        sendControl(output, helloRequest())
        reader.readLine() // hello ok; any handshake fault surfaces as a dropped stream
        sendControl(output, tunnelOpenRequest())
        check(isOk(reader.readLine())) { "the tunnel to the Mac could not be opened" }
    }

    /**
     * Read the HTTP status line, drain the headers, and require a 2xx status, leaving
     * [reader] positioned at the first byte of the body.
     *
     * @param reader the connection's reader, positioned at the status line.
     * @param action what was being attempted, named in the failure message.
     * @throws IllegalStateException when the status is absent or not a success.
     */
    fun requireSuccess(
        reader: BufferedReader,
        action: String,
    ) {
        val code = readHttpStatus(reader)
        check(code != null && code in HTTP_OK_MIN..HTTP_OK_MAX) {
            "the Mac rejected $action (HTTP ${code ?: "no status"})"
        }
    }

    /** Read the status line and drain response headers; return the status code, or null. */
    private fun readHttpStatus(reader: BufferedReader): Int? {
        val code = reader.readLine()?.split(" ")?.getOrNull(1)?.toIntOrNull()
        do {
            val header = reader.readLine()
        } while (!header.isNullOrEmpty())
        return code
    }

    private fun sendControl(
        output: OutputStream,
        request: ControlRequest,
    ) {
        val line = json.encodeToString(ControlRequest.serializer(), request)
        output.write((line + "\n").toByteArray())
        output.flush()
    }

    private fun isOk(line: String?): Boolean =
        line != null &&
            runCatching {
                json.parseToJsonElement(line).jsonObject["ok"]?.jsonPrimitive?.boolean
            }.getOrNull() == true

    private fun helloRequest() =
        ControlRequest(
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
        ControlRequest(
            id = "2",
            method = "tunnel.open",
            params =
                buildJsonObject {
                    put("node_id", macPeer.nodeId)
                    put("alpn", TunnelRequest.DATA_ALPN)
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

    companion object {
        private const val CLIENT_VERSION = "0.3.1"
        private const val PROTOCOL_VERSION = 1
        private const val HTTP_OK_MIN = 200
        private const val HTTP_OK_MAX = 299

        /** The codec the tunneling clients share: lenient on unknown fields, explicit on defaults. */
        val DEFAULT_JSON: Json =
            Json {
                ignoreUnknownKeys = true
                encodeDefaults = true
            }

        /**
         * Build a `GET` request. `Connection: close` bounds the reply so a reader that
         * drains to end-of-stream terminates.
         *
         * @param path the request path.
         * @return the full HTTP/1.1 request text.
         */
        fun get(path: String): String = request("GET", path, null)

        /**
         * Build a `POST` request carrying a JSON body.
         *
         * @param path the request path.
         * @param body the JSON body.
         * @return the full HTTP/1.1 request text.
         */
        fun post(
            path: String,
            body: String,
        ): String = request("POST", path, body)

        /**
         * Build a `PUT` request carrying a JSON body.
         *
         * @param path the request path.
         * @param body the JSON body.
         * @return the full HTTP/1.1 request text.
         */
        fun put(
            path: String,
            body: String,
        ): String = request("PUT", path, body)

        /**
         * Build any request: a JSON body when [body] is given (PATCH, DELETE and the rest),
         * none otherwise. `Connection: close` bounds the reply so a reader that drains to
         * end-of-stream terminates.
         *
         * @param method the HTTP method.
         * @param path the request path.
         * @param body the JSON body, or null for a bodiless request.
         * @param headers extra request headers (routing ids); a control character in one drops it.
         * @return the full HTTP/1.1 request text.
         */
        fun request(
            method: String,
            path: String,
            body: String?,
            headers: Map<String, String> = emptyMap(),
        ): String =
            buildString {
                append("$method $path HTTP/1.1\r\n")
                append("Host: sotto\r\n")
                append("Accept: application/json\r\n")
                // A name or value that could end the header block is never written.
                headers.forEach { (name, value) ->
                    if (name.none(Char::isISOControl) && value.none(Char::isISOControl) && ':' !in name) {
                        append("$name: $value\r\n")
                    }
                }
                if (body != null) {
                    append("Content-Type: application/json\r\n")
                    append("Content-Length: ${body.toByteArray().size}\r\n")
                }
                append("Connection: close\r\n\r\n")
                if (body != null) append(body)
            }
    }
}

@Serializable
private data class ControlRequest(val id: String, val method: String, val params: JsonObject)
