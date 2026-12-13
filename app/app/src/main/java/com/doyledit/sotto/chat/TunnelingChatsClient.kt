// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import android.util.Log
import com.doyledit.sotto.diagnostics.LinkEventCollapser
import com.doyledit.sotto.transport.MacPeer
import com.doyledit.sotto.transport.SidecarConnector
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import java.net.URLEncoder

/**
 * The production [ChatsClient]: it manages the Mac's canonical chat list over the iroh
 * transport, one HTTP request per call, through the shared [SidecarHttpExchange] (the
 * same tunnel [TunnelingChatCompletionsClient] streams completions over).
 *
 * It speaks the REST chat surface of docs/specs/data-and-rest.md: `GET /v1/chats`,
 * `PATCH /v1/chats/{id}`, `DELETE /v1/chats/{id}`, `GET /v1/chats/{id}/messages`, and
 * `POST /v1/chats/{id}/warm`.
 * A refused request throws a [RestHttpException] carrying its status and error envelope (the
 * listings through the shared [drainPages], the rest through [requireOk]); a transport fault,
 * or a reply with no status, throws a plain [IllegalStateException]. The [ConversationViewModel]
 * catches both and surfaces them, so a failed management action never crashes the scope.
 *
 * Arguments:
 *     connector: Opens one duplex connection to the local sidecar per call.
 *     macPeer: The paired Mac to dial (its NodeId and optional address).
 *     ioDispatcher: The dispatcher the blocking socket work runs on.
 *     json: The codec for the request and response bodies.
 *     maxMessagePages: The runaway guard on one chat's message pages.
 *     maxChatPages: The cap on pages one chat listing drains.
 *     linkEvents: Where each request's outcome is recorded in the diagnostics log.
 */
@Suppress("LongParameterList")
class TunnelingChatsClient(
    connector: SidecarConnector,
    macPeer: MacPeer,
    ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
    private val json: Json = RestJson,
    private val maxMessagePages: Int = MAX_MESSAGE_PAGES,
    private val maxChatPages: Int = MAX_CHAT_PAGES,
    linkEvents: LinkEventCollapser = LinkEventCollapser.None,
) : ChatsClient {
    private val exchange = SidecarHttpExchange(connector, macPeer, ioDispatcher, json, linkEvents)

    /**
     * Lists every chat, following `next_cursor` until it ends or [maxChatPages] pages have
     * been read (data-and-rest.md 4.5). Pages run most recently active first.
     */
    override suspend fun list(hidden: HiddenFilter): List<Chat> {
        val path = "/v1/chats?limit=$PAGE_LIMIT&hidden=${hidden.wire}"
        return drainChats(path)
    }

    /**
     * Lists one project's chats with the Mac's `project_id` filter (data-and-rest.md 4.5), so a
     * project screen reads only its own chats rather than every chat the owner has.
     */
    override suspend fun listInProject(
        projectId: String,
        hidden: HiddenFilter,
    ): List<Chat> {
        val project = URLEncoder.encode(projectId, Charsets.UTF_8.name())
        return drainChats("/v1/chats?limit=$PAGE_LIMIT&hidden=${hidden.wire}&project_id=$project")
            // A Mac that ignores the filter answers every chat; the list stays this project's.
            .filter { it.projectId == projectId }
    }

    private suspend fun drainChats(path: String): List<Chat> =
        exchange.drainPages(path, "chats", maxChatPages) { body ->
            val page = json.decodeFromString(ChatPage.serializer(), body)
            RestPage(page.items.map { it.toChat() }, page.nextCursor)
        }

    override suspend fun rename(
        id: String,
        title: String?,
    ): Chat {
        // An explicit "title" key, never an empty body: `{}` also clears, but only as a legacy exception.
        val body = buildJsonObject { put("title", title?.ifBlank { null }) }
        return patch(id, body.toString(), "the chat rename")
    }

    override suspend fun update(
        id: String,
        pinned: Boolean?,
        hidden: Boolean?,
        shared: Boolean?,
        projectId: String?,
    ): Chat {
        // An empty body would PATCH `{}`, which the Mac reads as "clear the title" (4.8).
        require(pinned != null || hidden != null || shared != null || projectId != null) {
            "update needs at least one field to change"
        }
        // The Mac refuses hiding a chat with a 422; fail here with a clear reason instead.
        require(hidden != true) { "a chat cannot be hidden from the app; only hidden = false (Keep) is allowed" }
        val body =
            buildJsonObject {
                pinned?.let { put("pinned", it) }
                hidden?.let { put("hidden", it) }
                shared?.let { put("shared", it) }
                projectId?.let { put("project_id", it) }
            }
        return patch(id, body.toString(), "the chat update")
    }

    private suspend fun patch(
        id: String,
        body: String,
        what: String,
    ): Chat {
        val response = exchange.send("PATCH", "/v1/chats/$id", body).requireOk(what)
        return json.decodeFromString(ChatWire.serializer(), response.body).toChat()
    }

    @Suppress("TooGenericExceptionCaught")
    override suspend fun warm(id: String) {
        try {
            val response = exchange.send("POST", "/v1/chats/$id/warm", null)
            if (!response.ok) Log.w(TAG, "warming chat failed (HTTP ${response.code})")
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            Log.w(TAG, "warming chat failed", e)
        }
    }

    override suspend fun delete(id: String) {
        exchange.send("DELETE", "/v1/chats/$id", null).requireOk("the chat delete")
    }

    /**
     * Reads the chat to its end, following `next_cursor` (data-and-rest.md 4.7; pages run oldest
     * first), and keeps only the newest [MESSAGE_WINDOW] rendered messages as it goes. A long
     * chat reopened from the drawer therefore ends at its newest exchange, which is the context
     * the next turn sends, and the transcript stays bounded however long the chat is.
     *
     * A list that does not end within [maxMessagePages] pages (a runaway server) throws rather
     * than returning what was read: that would be the chat's older half, and binding the
     * conversation to it would send the next turn without the latest exchanges.
     */
    override suspend fun messages(id: String): List<ChatMessage> {
        val window = ArrayDeque<ChatMessage>()
        var cursor: String? = null
        repeat(maxMessagePages) {
            val query = cursor?.let { "&cursor=${URLEncoder.encode(it, Charsets.UTF_8.name())}" }.orEmpty()
            val page = "/v1/chats/$id/messages?limit=$PAGE_LIMIT$query"
            val response = exchange.send("GET", page, null).requireOk("the messages read")
            val decoded = json.decodeFromString(MessagePage.serializer(), response.body)
            decoded.items.forEach { wire ->
                wire.toMessage()?.let(window::addLast)
                if (window.size > MESSAGE_WINDOW) window.removeFirst()
            }
            cursor = decoded.nextCursor ?: return window.toList()
        }
        error("the chat's message list did not end within $maxMessagePages pages")
    }

    private companion object {
        const val TAG = "TunnelingChatsClient"
        const val PAGE_LIMIT = 200

        /** The cap on pages one chat listing drains. */
        const val MAX_CHAT_PAGES = 50

        /** How many of a chat's newest messages a reopened chat keeps. */
        const val MESSAGE_WINDOW = 200

        /** The runaway guard: a chat whose list runs past this many pages fails to load. */
        const val MAX_MESSAGE_PAGES = 500
    }
}

private fun ChatWire.toChat() =
    Chat(
        id = id,
        title = title,
        createdAt = createdAt,
        projectId = projectId,
        origin = origin,
        hidden = hidden,
        pinned = pinned,
        shared = shared,
        lastActivityAt = lastActivityAt ?: createdAt,
        userTurns = userTurns,
    )

private fun MessageWire.toMessage(): ChatMessage? =
    when (role) {
        "user" -> ChatMessage(Role.User, content)
        "assistant" ->
            ChatMessage(
                Role.Assistant,
                content,
                activity = activity.orEmpty().mapNotNull(ActivityItemWire::toActivityItem),
            )
        else -> null // system and tool turns are not rendered (see Role).
    }

@Serializable
private data class ChatWire(
    val id: String,
    @SerialName("project_id") val projectId: String? = null,
    val title: String? = null,
    @SerialName("created_at") val createdAt: Double = 0.0,
    val origin: String = "app",
    val hidden: Boolean = false,
    val pinned: Boolean = false,
    val shared: Boolean = false,
    @SerialName("last_activity_at") val lastActivityAt: Double? = null,
    @SerialName("user_turns") val userTurns: Int = 0,
)

@Serializable
private data class ChatPage(
    val items: List<ChatWire> = emptyList(),
    @SerialName("next_cursor") val nextCursor: String? = null,
)

@Serializable
private data class MessageWire(
    val role: String,
    val content: String,
    val activity: List<ActivityItemWire>? = null,
)

@Serializable
private data class MessagePage(
    val items: List<MessageWire> = emptyList(),
    @SerialName("next_cursor") val nextCursor: String? = null,
)
