// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import com.doyledit.sotto.diagnostics.LinkEventCollapser
import com.doyledit.sotto.diagnostics.LinkFailure
import com.doyledit.sotto.diagnostics.LinkFailureMapper
import com.doyledit.sotto.transport.MacPeer
import com.doyledit.sotto.transport.SidecarConnector
import com.doyledit.sotto.transport.useConnection
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.FlowCollector
import kotlinx.coroutines.flow.catch
import kotlinx.coroutines.flow.emitAll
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
 * The request carries the conversation's chat binding as the routing headers, and the
 * routing ids the Mac echoes in the response head arrive first as a [StreamEvent.Routed]
 * (docs/specs/api.md 7.1 and 7.4, issue #444); [completionRequest] and [readResponseHead]
 * hold that framing.
 * The sidecar delivers the response as HTTP/1.1 chunked, whose chunk-size lines the
 * parser ignores (they are not `data:` frames), so no explicit de-chunking is needed
 * for the small one-frame-per-chunk events the orchestrator emits.
 *
 * Every failure resolves to a terminal [StreamEvent.Failed] rather than throwing, so
 * one bad turn never takes down the collector.
 */
@Suppress("LongParameterList") // seams for tests; every one but the first two is defaulted
class TunnelingChatCompletionsClient(
    private val connector: SidecarConnector,
    private val macPeer: MacPeer,
    private val model: String = DEFAULT_MODEL,
    private val ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
    private val json: Json = DEFAULT_JSON,
    /** The surface this client's turns come from; only the wake overlay's sends a header. */
    internal val origin: ChatOrigin = ChatOrigin.APP,
    /** Where each turn's link outcome goes (issue #464). */
    private val linkEvents: LinkEventCollapser = LinkEventCollapser.None,
    private val clock: () -> Long = System::currentTimeMillis,
) : ChatCompletionsClient {
    override fun stream(
        messages: List<ChatMessage>,
        voice: Boolean,
        turnId: String?,
        binding: ChatBinding?,
        think: Boolean,
    ): Flow<StreamEvent> =
        flow {
            // Set once the response starts, so a reset mid-stream can still log its lifetime.
            val started = LongArray(1) { NOT_STARTED }
            emitAll(
                exchange(messages, voice, turnId, binding, think, started)
                    .catch { cause ->
                        // Logging skips a cancellation; the failure event is emitted exactly as before.
                        if (cause !is CancellationException) {
                            val lifetime =
                                started[0].takeIf { it != NOT_STARTED }?.let { (clock() - it).coerceAtLeast(0) }
                            linkEvents.failure(cause, durationMillis = lifetime)
                        }
                        emit(StreamEvent.Failed(cause.message ?: "transport error", MAC_UNREACHABLE))
                    },
            )
        }
            .flowOn(ioDispatcher)

    /** The dial, handshake, request and response, as a flow that may throw; [stream] catches it. */
    private fun exchange(
        messages: List<ChatMessage>,
        voice: Boolean,
        turnId: String?,
        binding: ChatBinding?,
        think: Boolean,
        started: LongArray,
    ): Flow<StreamEvent> =
        flow {
            connector.useConnection { connection ->
                val reader = connection.input.bufferedReader()
                val output = connection.output

                sendControl(output, helloRequest())
                reader.readLine() // hello ok; any handshake fault surfaces as a dropped stream

                sendControl(output, tunnelOpenRequest())
                val tunnelReply = reader.readLine()
                if (!isOk(tunnelReply)) {
                    linkEvents.failure(LinkFailureMapper.fromTunnelRefusal(errorCode(tunnelReply)))
                    emit(StreamEvent.Failed("the tunnel to the Mac could not be opened", MAC_UNREACHABLE))
                    return@useConnection
                }

                val request = completionRequest(json, model, messages, voice, turnId, binding, origin, think)
                output.write(request.toByteArray())
                output.flush()
                started[0] = clock()
                streamHttpResponse(reader, started[0])
            }
        }

    private suspend fun FlowCollector<StreamEvent>.streamHttpResponse(
        reader: BufferedReader,
        startedAt: Long,
    ) {
        val head = readResponseHead(reader)
        val code = head.status
        if (code == null) {
            // No status line at all: the tunnel opened but nothing on the far side answered
            // (the orchestrator is stopped), which is an unreachable Mac, not a Mac error.
            linkEvents.failure(LinkFailure.DROPPED)
            emit(StreamEvent.Failed("the Mac sent no HTTP response", MAC_UNREACHABLE))
            return
        }
        if (code !in HTTP_OK_MIN..HTTP_OK_MAX) {
            // Read the error body so a locked Mac and a chat the Mac no longer has surface as
            // their own codes ([httpFailure]); every other status is a plain HTTP error.
            // A 5xx is the Mac in trouble; any other answer means the link worked.
            if (code >= HTTP_SERVER_ERROR) linkEvents.failure(LinkFailure.HTTP_STATUS, code) else linkEvents.ok()
            emit(httpFailure(code, reader.readText()))
            return
        }
        // The echoed ids come first, ahead of any content, so the conversation binds to the
        // chat this turn landed in even if the stream dies later (issue #444).
        head.routed()?.let { emit(it) }
        if (!emitSseEvents(reader)) {
            linkEvents.failure(LinkFailure.DROPPED, durationMillis = (clock() - startedAt).coerceAtLeast(0))
            emit(StreamEvent.Failed("the stream ended before completion", MAC_UNREACHABLE))
        } else {
            linkEvents.ok((clock() - startedAt).coerceAtLeast(0))
        }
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

    /** The sidecar's fixed `error.code` from a control reply line, or null. Never the message. */
    private fun errorCode(line: String?): String? =
        line?.let {
            runCatching {
                json.parseToJsonElement(it).jsonObject["error"]?.jsonObject?.get("code")?.jsonPrimitive?.content
            }.getOrNull()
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

    companion object {
        private const val NOT_STARTED = -1L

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
         * The failure code for a turn the Mac refused because it is rotating its store key
         * (503 `rotation_in_progress`, issue #468). It lasts seconds, and the same turn works
         * afterward, so the conversation shows a short message rather than an HTTP error.
         */
        const val ROTATION_IN_PROGRESS = "rotation_in_progress"

        /**
         * The failure code for a turn whose bound chat the Mac no longer has: a `404` with
         * `chat_not_found` or `project_not_found` (api.md 7.3 rule 4), because the chat was
         * deleted on the Mac, its project was, or the phone now talks to another Mac (issue
         * #444). The conversation unbinds and gives the message back rather than resending it.
         */
        const val CHAT_GONE = "chat_gone"

        /**
         * The one model alias the Mac serves; it answers with whichever model is in use
         * and names it in each chunk's `model`.
         */
        private const val DEFAULT_MODEL = "sotto"
        private const val CLIENT_VERSION = "0.3.1"
        private const val DATA_ALPN = "sotto/data/1"
        private const val PROTOCOL_VERSION = 1
        private const val HTTP_SERVER_ERROR = 500
        private const val HTTP_OK_MIN = 200
        private const val HTTP_OK_MAX = 299
        private val DEFAULT_JSON =
            Json {
                ignoreUnknownKeys = true
                encodeDefaults = true
            }
    }
}

@Serializable
private data class ControlRequest(val id: String, val method: String, val params: JsonObject)
