// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import com.doyledit.sotto.transport.MacPeer
import com.doyledit.sotto.transport.SidecarConnector
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import java.net.URLEncoder

/**
 * The production [ChatsClient]: it manages the Mac's canonical chat list over the iroh
 * transport, one HTTP request per call, through the shared [SidecarHttpExchange] (the
 * same tunnel [TunnelingChatCompletionsClient] streams completions over).
 *
 * It speaks the REST chat surface of docs/specs/data-and-rest.md: `GET /v1/chats`,
 * `PATCH /v1/chats/{id}`, `DELETE /v1/chats/{id}`, and `GET /v1/chats/{id}/messages`.
 * A non-2xx status or any transport fault throws an [IllegalStateException], which the
 * [ConversationViewModel] catches and surfaces so a failed management action never crashes
 * the scope.
 *
 * Arguments:
 *     connector: Opens one duplex connection to the local sidecar per call.
 *     macPeer: The paired Mac to dial (its NodeId and optional address).
 *     ioDispatcher: The dispatcher the blocking socket work runs on.
 *     json: The codec for the request and response bodies.
 */
class TunnelingChatsClient(
    connector: SidecarConnector,
    macPeer: MacPeer,
    ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
    private val json: Json = DEFAULT_JSON,
) : ChatsClient {
    private val exchange = SidecarHttpExchange(connector, macPeer, ioDispatcher, json)

    override suspend fun list(): List<Chat> {
        val response = exchange.send("GET", "/v1/chats?limit=$PAGE_LIMIT", null)
        check(response.ok) { "the Mac returned HTTP ${response.code} listing chats" }
        return json.decodeFromString(ChatPage.serializer(), response.body).items.map { it.toChat() }
    }

    override suspend fun rename(
        id: String,
        title: String?,
    ): Chat {
        val body = json.encodeToString(ChatUpdateBody.serializer(), ChatUpdateBody(title = title?.ifBlank { null }))
        val response = exchange.send("PATCH", "/v1/chats/$id", body)
        check(response.ok) { "the Mac rejected the chat rename (HTTP ${response.code})" }
        return json.decodeFromString(ChatWire.serializer(), response.body).toChat()
    }

    override suspend fun delete(id: String) {
        val response = exchange.send("DELETE", "/v1/chats/$id", null)
        check(response.ok) { "the Mac rejected the chat delete (HTTP ${response.code})" }
    }

    /**
     * Reads every page of the chat, oldest first, following `next_cursor` (data-and-rest.md
     * 4.7), so a long chat reopened from the drawer ends at its newest exchange: that is the
     * context the next turn sends. [MAX_MESSAGE_PAGES] bounds a server that never ends the list.
     */
    override suspend fun messages(id: String): List<ChatMessage> {
        val messages = mutableListOf<ChatMessage>()
        var cursor: String? = null
        var pages = 0
        do {
            val query = cursor?.let { "&cursor=${URLEncoder.encode(it, Charsets.UTF_8.name())}" }.orEmpty()
            val response = exchange.send("GET", "/v1/chats/$id/messages?limit=$PAGE_LIMIT$query", null)
            check(response.ok) { "the Mac returned HTTP ${response.code} loading messages" }
            val decoded = json.decodeFromString(MessagePage.serializer(), response.body)
            decoded.items.mapNotNullTo(messages) { it.toMessage() }
            cursor = decoded.nextCursor
        } while (cursor != null && ++pages < MAX_MESSAGE_PAGES)
        return messages
    }

    private companion object {
        const val PAGE_LIMIT = 200

        /** At most this many pages (10,000 messages) are read for one chat. */
        const val MAX_MESSAGE_PAGES = 50
        val DEFAULT_JSON =
            Json {
                ignoreUnknownKeys = true
                encodeDefaults = true
            }
    }
}

private fun ChatWire.toChat() = Chat(id = id, title = title, createdAt = createdAt, projectId = projectId)

private fun MessageWire.toMessage(): ChatMessage? =
    when (role) {
        "user" -> ChatMessage(Role.User, content)
        "assistant" -> ChatMessage(Role.Assistant, content)
        else -> null // system and tool turns are not rendered (see Role).
    }

@Serializable
private data class ChatWire(
    val id: String,
    @SerialName("project_id") val projectId: String? = null,
    val title: String? = null,
    @SerialName("created_at") val createdAt: Double = 0.0,
)

@Serializable
private data class ChatPage(val items: List<ChatWire> = emptyList())

@Serializable
private data class ChatUpdateBody(val title: String? = null)

@Serializable
private data class MessageWire(val role: String, val content: String)

@Serializable
private data class MessagePage(
    val items: List<MessageWire> = emptyList(),
    @SerialName("next_cursor") val nextCursor: String? = null,
)
