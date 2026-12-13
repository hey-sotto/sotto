// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import java.io.BufferedReader

// The HTTP framing of one completion turn over the tunnel: the request
// [TunnelingChatCompletionsClient] writes, and the response head it reads back. Split out of
// the client so the client keeps to the transport handshake and the SSE stream.

/** The header that names the project a turn belongs to, sent and echoed (api.md 7.1, 7.4). */
private const val PROJECT_HEADER = "X-Sotto-Project-Id"

/** The header that names the chat a turn belongs to, sent and echoed (api.md 7.1, 7.4). */
private const val CHAT_HEADER = "X-Sotto-Chat-Id"

/** The header that says a turn came from the wake-word overlay (api.md 7.8). */
private const val ORIGIN_HEADER = "X-Sotto-Origin"

/** The header that asks the Mac to let the model think before it answers. */
private const val THINK_HEADER = "X-Sotto-Think"

/**
 * The routing id values the phone sends or adopts. The Mac's ids are UUIDs; anything that is
 * not plain visible text could break the header block, so it is neither sent nor adopted.
 */
private val ROUTING_ID_FORMAT = Regex("^[0-9A-Za-z._:-]{1,128}$")

/**
 * The status line and the routing headers of a completion response.
 *
 * @property status the HTTP status code, or null when the Mac sent no status line.
 * @property projectId the echoed `X-Sotto-Project-Id`, or null.
 * @property chatId the echoed `X-Sotto-Chat-Id`, or null.
 */
internal data class ResponseHead(
    val status: Int?,
    val projectId: String?,
    val chatId: String?,
) {
    /** The routing echo as a stream event, or null when the Mac echoed no id at all. */
    fun routed(): StreamEvent.Routed? =
        if (projectId == null && chatId == null) null else StreamEvent.Routed(projectId = projectId, chatId = chatId)
}

/**
 * Read the status line and every response header, keeping the routing ids the Mac echoes
 * (api.md 7.4). Header names compare case-insensitively, as HTTP requires.
 *
 * @param reader the response, positioned at its status line.
 * @return the status and routing ids; the reader is left at the start of the body.
 */
internal fun readResponseHead(reader: BufferedReader): ResponseHead {
    val status = reader.readLine()?.split(" ")?.getOrNull(1)?.toIntOrNull()
    var projectId: String? = null
    var chatId: String? = null
    while (true) {
        val line = reader.readLine()
        if (line.isNullOrEmpty()) break
        val name = line.substringBefore(':').trim()
        val value = line.substringAfter(':', "").trim().takeIf(ROUTING_ID_FORMAT::matches)
        when {
            name.equals(PROJECT_HEADER, ignoreCase = true) -> projectId = value
            name.equals(CHAT_HEADER, ignoreCase = true) -> chatId = value
        }
    }
    return ResponseHead(status, projectId, chatId)
}

/** The status a locked Mac answers with (503 `orchestrator_locked`, api.md 9). */
private const val HTTP_LOCKED = 503

/** What a turn says when the Mac is re-encrypting its store (503 `rotation_in_progress`). */
internal const val ROTATION_MESSAGE = "The Mac is rotating its key, try again in a moment."

/** The status of an unknown project or chat (api.md 7.3, rule 4). */
private const val HTTP_NOT_FOUND = 404

/** The error-envelope codes that mean the bound chat is gone from the Mac. */
private val CHAT_GONE_CODE = Regex("\"code\"\\s*:\\s*\"(chat_not_found|project_not_found)\"")

/**
 * Classify a non-2xx completion response by its status and error envelope.
 *
 * A locked Mac (`503 orchestrator_locked`) gets its own code so the unlocking decorator can
 * deliver the store key and retry only that case (issue #363). A `404` naming the chat or its
 * project gets [TunnelingChatCompletionsClient.CHAT_GONE] with [CHAT_GONE_NOTICE], so the
 * conversation can unbind (issue #444). Each match reads the body as text rather than decoding
 * it, which tolerates the chunk framing a small single-chunk body can carry.
 *
 * @param code the HTTP status, outside 2xx.
 * @param body the response body, read to its end.
 * @return the turn's terminal failure.
 */
internal fun httpFailure(
    code: Int,
    body: String,
): StreamEvent.Failed =
    when {
        code == HTTP_LOCKED && body.contains(TunnelingChatCompletionsClient.ORCHESTRATOR_LOCKED) ->
            StreamEvent.Failed("the server returned HTTP $code", TunnelingChatCompletionsClient.ORCHESTRATOR_LOCKED)
        code == HTTP_LOCKED && body.contains(TunnelingChatCompletionsClient.ROTATION_IN_PROGRESS) ->
            StreamEvent.Failed(ROTATION_MESSAGE, TunnelingChatCompletionsClient.ROTATION_IN_PROGRESS)
        code == HTTP_NOT_FOUND && CHAT_GONE_CODE.containsMatchIn(body) ->
            StreamEvent.Failed(CHAT_GONE_NOTICE, TunnelingChatCompletionsClient.CHAT_GONE)
        else -> StreamEvent.Failed("the server returned HTTP $code", TunnelingChatCompletionsClient.MAC_HTTP_ERROR)
    }

/**
 * Build the HTTP request for one streamed completion turn.
 *
 * The chat binding travels only as the canonical headers (api.md 7.1), never also as body
 * fields: a header and a body field that disagree are a `400 id_conflict` (api.md 7.3).
 *
 * @param json the codec for the request body.
 * @param model the model alias the request names.
 * @param messages the conversation so far, oldest first.
 * @param voice true for a spoken turn.
 * @param turnId the voice surface's turn id, or null.
 * @param binding the chat the conversation is bound to, or null for a new conversation.
 * @param origin the surface the turn came from; only the wake-word overlay sends a header.
 * @param think true when the user asked for a deliberate answer. Sent as `X-Sotto-Think: 1`
 *     only on a typed turn: a voice turn never thinks, so the header is never sent with it.
 * @return the request head and body, ready to write to the tunnel.
 */
@Suppress("LongParameterList") // one value per request field; grouping them adds nothing
internal fun completionRequest(
    json: Json,
    model: String,
    messages: List<ChatMessage>,
    voice: Boolean,
    turnId: String?,
    binding: ChatBinding?,
    origin: ChatOrigin = ChatOrigin.APP,
    think: Boolean = false,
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
        // Only the overlay says where the turn came from (api.md 7.8): a chat it starts stays
        // out of the chat list. In-app voice and typed turns send nothing.
        origin.header?.let { append("$ORIGIN_HEADER: $it\r\n") }
        // Thinking is a typed-turn choice: a spoken reply is never deliberated, so the header is
        // absent on every voice turn, whatever the caller asked for.
        if (think && !voice) append("$THINK_HEADER: 1\r\n")
        // Only a well-formed id: the Mac refuses anything else with a 400, and a value that is
        // not plain text must never reach the header block.
        val sendableTurnId = turnId?.takeIf(TunnelingChatCompletionsClient.TURN_ID_FORMAT::matches)
        sendableTurnId?.let { append("X-Sotto-Turn-Id: $it\r\n") }
        // A binding whose ids cannot be sent is sent as no chat at all, which costs the thread
        // but not the turn (half of it would be a 404 or the wrong project).
        binding?.takeIf(::isSendable)?.let { bound ->
            bound.projectId?.let { append("$PROJECT_HEADER: $it\r\n") }
            bound.chatId?.let { append("$CHAT_HEADER: $it\r\n") }
        }
        append("Content-Length: ${body.toByteArray().size}\r\n")
        append("Connection: close\r\n\r\n")
        append(body)
    }
}

/** Whether every id in [binding] is safe to put in a header. */
private fun isSendable(binding: ChatBinding): Boolean =
    binding.chatId?.let(ROUTING_ID_FORMAT::matches) != false &&
        binding.projectId?.let(ROUTING_ID_FORMAT::matches) != false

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
private data class ChatCompletionRequest(
    val model: String,
    val messages: List<WireMessage>,
    val stream: Boolean = true,
)

@Serializable
private data class WireMessage(val role: String, val content: String)
