// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import com.doyledit.sotto.transport.MacPeer
import com.doyledit.sotto.transport.SidecarConnector
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.FlowCollector
import kotlinx.coroutines.flow.catch
import kotlinx.coroutines.flow.flow
import kotlinx.coroutines.flow.flowOn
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
 * The production [ChatCompletionsClient]: it runs a chat turn over the iroh transport
 * exactly as the phone will, and exactly as the laptop probe validated end to end.
 *
 * Per turn it opens one duplex connection to the local sidecar, performs the `hello`
 * and `tunnel.open` control handshake (NDJSON, transport spec 2.2/2.5) to dial the
 * Mac by [macNodeId], then writes an HTTP POST to `/v1/chat/completions` over the
 * now-raw passthrough and decodes the streamed SSE response with [ChatStreamParser].
 * The sidecar delivers the response as HTTP/1.1 chunked, whose chunk-size lines the
 * parser ignores (they are not `data:` frames), so no explicit de-chunking is needed
 * for the small one-frame-per-chunk events the orchestrator emits.
 *
 * Every failure resolves to a terminal [StreamEvent.Failed] rather than throwing, so
 * one bad turn never takes down the collector.
 */
class TunnelingChatCompletionsClient(
    private val connector: SidecarConnector,
    private val macPeer: MacPeer,
    private val model: String = DEFAULT_MODEL,
    private val ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
    private val json: Json = DEFAULT_JSON,
) : ChatCompletionsClient {
    override fun stream(
        messages: List<ChatMessage>,
        voice: Boolean,
    ): Flow<StreamEvent> = stream(messages, voice, null)

    override fun stream(
        messages: List<ChatMessage>,
        voice: Boolean,
        turnId: String?,
    ): Flow<StreamEvent> =
        flow {
            connector.open().use { connection ->
                val reader = connection.input.bufferedReader()
                val output = connection.output

                sendControl(output, helloRequest())
                reader.readLine() // hello ok; any handshake fault surfaces as a dropped stream

                sendControl(output, tunnelOpenRequest())
                if (!isOk(reader.readLine())) {
                    emit(StreamEvent.Failed("the tunnel to the Mac could not be opened", MAC_UNREACHABLE))
                    return@use
                }

                output.write(httpRequest(messages, voice, turnId).toByteArray())
                output.flush()
                streamHttpResponse(reader)
            }
        }
            .catch { cause -> emit(StreamEvent.Failed(cause.message ?: "transport error", MAC_UNREACHABLE)) }
            .flowOn(ioDispatcher)

    private suspend fun FlowCollector<StreamEvent>.streamHttpResponse(reader: BufferedReader) {
        val code = readHttpStatus(reader)
        if (code == null) {
            // No status line at all: the tunnel opened but nothing on the far side answered
            // (the orchestrator is stopped), which is an unreachable Mac, not a Mac error.
            emit(StreamEvent.Failed("the Mac sent no HTTP response", MAC_UNREACHABLE))
            return
        }
        if (code !in HTTP_OK_MIN..HTTP_OK_MAX) {
            // Read the error body so a locked Mac (503 orchestrator_locked, api.md 9) is
            // surfaced as its own code. That lets the unlocking decorator retry only a
            // genuinely locked turn, rather than probing readiness on every HTTP error. The
            // substring match is robust to chunk framing (the token is not split in a small
            // single-chunk body), the same tolerance the readiness probe uses.
            val body = reader.readText()
            val failureCode =
                if (code == HTTP_LOCKED && body.contains(ORCHESTRATOR_LOCKED)) ORCHESTRATOR_LOCKED else MAC_HTTP_ERROR
            emit(StreamEvent.Failed("the server returned HTTP $code", failureCode))
            return
        }
        if (!emitSseEvents(reader)) {
            emit(StreamEvent.Failed("the stream ended before completion", MAC_UNREACHABLE))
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

    /**
     * Decode SSE lines into events; return whether a terminal (Done/Failed) event arrived.
     * The first line that names a served model is preceded by one [StreamEvent.ServedBy],
     * and no later line in the turn emits another.
     */
    private suspend fun FlowCollector<StreamEvent>.emitSseEvents(reader: BufferedReader): Boolean {
        var servedReported = false
        while (true) {
            val line = reader.readLine() ?: return false
            if (!servedReported) {
                ChatStreamParser.servedModel(line)?.let { served ->
                    servedReported = true
                    emit(StreamEvent.ServedBy(served))
                }
            }
            val event = ChatStreamParser.parseLine(line) ?: continue
            emit(event)
            if (event is StreamEvent.Done || event is StreamEvent.Failed) return true
        }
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
        messages: List<ChatMessage>,
        voice: Boolean,
        turnId: String?,
    ): String {
        val body =
            json.encodeToString(
                ChatCompletionRequest.serializer(),
                ChatCompletionRequest(model, messages.map { it.toWire() }),
            )
        return buildString {
            append("POST /v1/chat/completions HTTP/1.1\r\n")
            append("Host: sotto\r\n")
            append("Content-Type: application/json\r\n")
            append("Accept: text/event-stream\r\n")
            if (voice) append("X-Sotto-Voice: true\r\n")
            // Only a well-formed id: the Mac refuses anything else with a 400, and a value that is
            // not plain text must never reach the header block.
            turnId?.takeIf(TURN_ID_FORMAT::matches)?.let { append("X-Sotto-Turn-Id: $it\r\n") }
            append("Content-Length: ${body.toByteArray().size}\r\n")
            append("Connection: close\r\n\r\n")
            append(body)
        }
    }

    companion object {
        /** The `X-Sotto-Turn-Id` format the Mac accepts (api.md); anything else is not sent. */
        val TURN_ID_FORMAT: Regex = Regex("^[0-9A-Za-z-]{8,64}$")

        /**
         * The failure code for a Mac that never answered: the dial failed, the transport
         * threw, or the stream died before it completed. It is the only failure the
         * on-device fallback reroutes on (see [FallbackChatCompletionsClient]), because
         * every other code means a reachable Mac reported something.
         */
        const val MAC_UNREACHABLE = "mac_unreachable"

        /** The failure code for a Mac that answered with a non-2xx HTTP status. */
        const val MAC_HTTP_ERROR = "mac_http_error"

        /**
         * The failure code for a Mac that refused the turn because its store is locked
         * (503 `orchestrator_locked`, issue #363). The unlocking decorator keys off this to
         * deliver the store key and retry, so a genuine 4xx/5xx never triggers that path.
         */
        const val ORCHESTRATOR_LOCKED = "orchestrator_locked"

        /**
         * The one model alias the Mac serves; it answers with whichever model is in use
         * and names it in each chunk's `model`.
         */
        private const val DEFAULT_MODEL = "sotto"
        private const val CLIENT_VERSION = "0.3.1"
        private const val DATA_ALPN = "sotto/data/1"
        private const val PROTOCOL_VERSION = 1
        private const val HTTP_OK_MIN = 200
        private const val HTTP_OK_MAX = 299
        private const val HTTP_LOCKED = 503
        private val DEFAULT_JSON =
            Json {
                ignoreUnknownKeys = true
                encodeDefaults = true
            }
    }
}

/** A transcript message as the completion request carries it. */
private fun ChatMessage.toWire() =
    WireMessage(
        role =
            when (role) {
                Role.User -> "user"
                Role.Assistant -> "assistant"
            },
        content = content,
    )

@Serializable
private data class ControlRequest(val id: String, val method: String, val params: JsonObject)

@Serializable
private data class ChatCompletionRequest(
    val model: String,
    val messages: List<WireMessage>,
    val stream: Boolean = true,
)

@Serializable
private data class WireMessage(val role: String, val content: String)
