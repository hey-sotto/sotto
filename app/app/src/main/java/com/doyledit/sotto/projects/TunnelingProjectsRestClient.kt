// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.projects

import com.doyledit.sotto.chat.RestHttpException
import com.doyledit.sotto.chat.RestJson
import com.doyledit.sotto.chat.RestPage
import com.doyledit.sotto.chat.SidecarHttpExchange
import com.doyledit.sotto.chat.drainPages
import com.doyledit.sotto.chat.requireOk
import com.doyledit.sotto.diagnostics.LinkEventCollapser
import com.doyledit.sotto.transport.MacPeer
import com.doyledit.sotto.transport.SidecarConnector
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

/**
 * The production [ProjectsRestClient]: one HTTP request per call through the shared
 * [SidecarHttpExchange], the same tunnel the chat clients use. A refused request throws a
 * [RestHttpException] carrying the Mac's error envelope.
 *
 * Arguments:
 *     connector: Opens one duplex connection to the local sidecar per call.
 *     macPeer: The paired Mac to dial.
 *     ioDispatcher: The dispatcher the blocking socket work runs on.
 *     json: The codec for the request and response bodies.
 *     maxPages: The cap on pages one project listing drains.
 *     linkEvents: Where each request's outcome is recorded in the diagnostics log.
 */
class TunnelingProjectsRestClient(
    connector: SidecarConnector,
    macPeer: MacPeer,
    ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
    private val json: Json = RestJson,
    private val maxPages: Int = MAX_PAGES,
    linkEvents: LinkEventCollapser = LinkEventCollapser.None,
) : ProjectsRestClient {
    private val exchange = SidecarHttpExchange(connector, macPeer, ioDispatcher, json, linkEvents)

    override suspend fun list(): List<ProjectInfo> =
        exchange.drainPages("/v1/projects?limit=$PAGE_LIMIT", "projects", maxPages) { body ->
            val page = json.decodeFromString(ProjectPage.serializer(), body)
            RestPage(page.items.map { it.toInfo() }, page.nextCursor)
        }

    /**
     * Reads one project (`GET /v1/projects/{id}`, data-and-rest.md 4.3) rather than draining
     * the whole listing to find it. The contract's 404 for an unknown project is null; any
     * other refusal throws.
     */
    override suspend fun find(id: String): ProjectInfo? {
        val response =
            try {
                exchange.send("GET", "/v1/projects/$id", null).requireOk("the project read")
            } catch (refused: RestHttpException) {
                if (refused.isUnknownProject) return null
                throw refused
            }
        return json.decodeFromString(ProjectWire.serializer(), response.body).toInfo()
    }

    override suspend fun create(name: String): ProjectInfo =
        project("POST", "/v1/projects", buildJsonObject { put("name", name) }.toString(), "the project create")

    override suspend fun rename(
        id: String,
        name: String,
    ): ProjectInfo {
        val body = buildJsonObject { put("name", name) }.toString()
        return project("PATCH", "/v1/projects/$id", body, "the project rename")
    }

    override suspend fun setInstructions(
        id: String,
        text: String?,
    ): ProjectInfo =
        project(
            "PATCH",
            "/v1/projects/$id",
            buildJsonObject { put("instructions", text) }.toString(),
            "the instructions change",
        )

    override suspend fun delete(id: String) {
        exchange.send("DELETE", "/v1/projects/$id", null).requireOk("the project delete")
    }

    override suspend fun notes(id: String): NotesView {
        val response = exchange.send("GET", "/v1/projects/$id/notes", null).requireOk("the notes read")
        val wire = json.decodeFromString(NotesWire.serializer(), response.body)
        return NotesView(wire.notes.map { it.toInfo() }, wire.tokensUsed, wire.tokenCap)
    }

    override suspend fun editNote(
        id: String,
        content: String,
    ): NoteInfo {
        val body = buildJsonObject { put("content", content) }.toString()
        val response = exchange.send("PATCH", "/v1/notes/$id", body).requireOk("the note edit")
        return json.decodeFromString(NoteWire.serializer(), response.body).toInfo()
    }

    override suspend fun deleteNote(id: String) {
        exchange.send("DELETE", "/v1/notes/$id", null).requireOk("the note delete")
    }

    private suspend fun project(
        method: String,
        path: String,
        body: String,
        what: String,
    ): ProjectInfo {
        val response = exchange.send(method, path, body).requireOk(what)
        return json.decodeFromString(ProjectWire.serializer(), response.body).toInfo()
    }

    private companion object {
        const val PAGE_LIMIT = 200

        /** The cap on pages one project listing drains. */
        const val MAX_PAGES = 50
    }
}

private fun ProjectWire.toInfo() = ProjectInfo(id = id, name = name, instructions = instructions, isDefault = isDefault)

private fun NoteWire.toInfo() =
    NoteInfo(
        id = id,
        chatId = chatId,
        chatTitle = chatTitle,
        content = content,
        ownerEdited = ownerEdited,
        createdAt = createdAt,
    )

@Serializable
private data class ProjectWire(
    val id: String,
    val name: String,
    val instructions: String? = null,
    @SerialName("is_default") val isDefault: Boolean = false,
)

@Serializable
private data class ProjectPage(
    val items: List<ProjectWire> = emptyList(),
    @SerialName("next_cursor") val nextCursor: String? = null,
)

@Serializable
private data class NoteWire(
    val id: String,
    @SerialName("chat_id") val chatId: String? = null,
    @SerialName("chat_title") val chatTitle: String? = null,
    val content: String,
    @SerialName("owner_edited") val ownerEdited: Boolean = false,
    @SerialName("created_at") val createdAt: Double = 0.0,
)

@Serializable
private data class NotesWire(
    val notes: List<NoteWire> = emptyList(),
    @SerialName("tokens_used") val tokensUsed: Int = 0,
    @SerialName("token_cap") val tokenCap: Int = 0,
)
