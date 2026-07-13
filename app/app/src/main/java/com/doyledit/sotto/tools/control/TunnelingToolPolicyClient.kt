// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools.control

import com.doyledit.sotto.tools.ToolPolicyWriteThrough
import com.doyledit.sotto.transport.MacPeer
import com.doyledit.sotto.transport.SidecarConnector
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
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

/**
 * The production [ToolPolicyWriteThrough]: it pushes one Tools-screen toggle to the Mac
 * canonical `tool_policy` store (docs/specs/tools.md section 4.1), which is the source of
 * truth for enablement.
 *
 * It speaks the same production transport as [TunnelingChatCompletionsClient]: over one
 * duplex connection to the local sidecar it performs the `hello` and `tunnel.open`
 * control handshake (NDJSON, transport.md 2.2/2.5) to dial the Mac by [macPeer], then
 * writes an HTTP `PUT /v1/tools/policy` over the now-raw passthrough and reads the plain
 * (non-streamed) HTTP response. A non-2xx status or any transport fault throws, which the
 * [com.doyledit.sotto.tools.ToolPolicyStore] catches so the optimistic local edit is
 * never lost; the reconciling sync retries later.
 *
 * This is the interim data-plane binding of the write-through until the SyncEngine
 * `tool_toggle` path (sync.md section 7.4) subsumes it. It is a one-way push (a stale
 * write the Mac rejects is not pulled back), so full two-way convergence against the
 * same row and its `updated_at` reconciliation arrives only with the bidirectional
 * SyncEngine.
 *
 * Arguments:
 *     connector: Opens one duplex connection to the local sidecar per write.
 *     macPeer: The paired Mac to dial (its NodeId and optional address).
 *     now: The wall-clock source for the edit's last-write-wins timestamp, in seconds.
 *     ioDispatcher: The dispatcher the blocking socket work runs on.
 *     json: The codec for the control handshake and the request body.
 */
class TunnelingToolPolicyClient(
    private val connector: SidecarConnector,
    private val macPeer: MacPeer,
    private val now: () -> Double = { System.currentTimeMillis() / 1000.0 },
    private val ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
    private val json: Json = DEFAULT_JSON,
) : ToolPolicyWriteThrough {
    override suspend fun write(
        toolName: String,
        enabled: Boolean,
    ) = withContext(ioDispatcher) {
        connector.open().use { connection ->
            val reader = connection.input.bufferedReader()
            val output = connection.output

            sendControl(output, helloRequest())
            reader.readLine() // hello ok; any handshake fault surfaces as a dropped stream

            sendControl(output, tunnelOpenRequest())
            check(isOk(reader.readLine())) { "the tunnel to the Mac could not be opened" }

            output.write(httpRequest(toolName, enabled).toByteArray())
            output.flush()

            val code = readHttpStatus(reader)
            check(code != null && code in HTTP_OK_MIN..HTTP_OK_MAX) {
                "the Mac rejected the tool-policy write (HTTP ${code ?: "no status"})"
            }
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
        toolName: String,
        enabled: Boolean,
    ): String {
        val body =
            json.encodeToString(
                ToolPolicySetBody.serializer(),
                ToolPolicySetBody(toolName = toolName, enabled = enabled, updatedAt = now()),
            )
        return buildString {
            append("PUT /v1/tools/policy HTTP/1.1\r\n")
            append("Host: sotto\r\n")
            append("Content-Type: application/json\r\n")
            append("Content-Length: ${body.toByteArray().size}\r\n")
            append("Connection: close\r\n\r\n")
            append(body)
        }
    }

    private companion object {
        const val CLIENT_VERSION = "0.3.1"
        const val DATA_ALPN = "sotto/data/1"
        const val PROTOCOL_VERSION = 1
        const val HTTP_OK_MIN = 200
        const val HTTP_OK_MAX = 299
        val DEFAULT_JSON =
            Json {
                ignoreUnknownKeys = true
                encodeDefaults = true
            }
    }
}

@Serializable
private data class ControlRequest(val id: String, val method: String, val params: JsonObject)

@Serializable
private data class ToolPolicySetBody(
    @kotlinx.serialization.SerialName("tool_name") val toolName: String,
    val enabled: Boolean,
    @kotlinx.serialization.SerialName("updated_at") val updatedAt: Double,
)
