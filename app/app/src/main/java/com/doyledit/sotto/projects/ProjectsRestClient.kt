// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.projects

import com.doyledit.sotto.chat.SidecarHttpExchange
import com.doyledit.sotto.transport.LocalSocketConnector
import com.doyledit.sotto.transport.MacPeer
import com.doyledit.sotto.transport.SidecarConnector
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import java.net.URLEncoder

/** A project as the phone's project management needs it (data-and-rest.md 3.1). */
data class ProjectInfo(
    val id: String,
    val name: String,
    val instructions: String? = null,
    /** True for the implicit default project: a chat in it is "not in a project". */
    val isDefault: Boolean = false,
)

/** One short note a shared chat wrote into its project (data-and-rest.md 3.5). */
data class NoteInfo(
    val id: String,
    val chatId: String? = null,
    val chatTitle: String? = null,
    val content: String,
    val ownerEdited: Boolean = false,
    val createdAt: Double = 0.0,
)

/** A project's live notes with the size of the notes block they render into (4.13). */
data class NotesView(
    val notes: List<NoteInfo> = emptyList(),
    val tokensUsed: Int = 0,
    val tokenCap: Int = 0,
)

/**
 * Manages projects and project notes on the Mac orchestrator (docs/specs/data-and-rest.md
 * sections 4.1, 4.2, 4.11 to 4.15) over the iroh sidecar. Distinct from the read-only
 * [ProjectsClient] the conversation uses for history: this is the write surface.
 *
 * Every method suspends and throws on a transport fault or a non-2xx status; callers catch
 * and surface the failure.
 */
interface ProjectsRestClient {
    /** Lists every project, following all pages. */
    suspend fun list(): List<ProjectInfo>

    /** Creates a project named [name]. */
    suspend fun create(name: String): ProjectInfo

    /** Renames a project. */
    suspend fun rename(
        id: String,
        name: String,
    ): ProjectInfo

    /** Sets a project's instructions; a null [text] clears them. */
    suspend fun setInstructions(
        id: String,
        text: String?,
    ): ProjectInfo

    /** Deletes a project and, on the Mac, every chat in it. */
    suspend fun delete(id: String)

    /** Reads a project's live notes and the notes-block meter. */
    suspend fun notes(id: String): NotesView

    /** Replaces a note's text as the owner. */
    suspend fun editNote(
        id: String,
        content: String,
    ): NoteInfo

    /** Deletes a note. */
    suspend fun deleteNote(id: String)
}

/**
 * The production [ProjectsRestClient]: one HTTP request per call through the shared
 * [SidecarHttpExchange], the same tunnel the chat clients use.
 *
 * Arguments:
 *     connector: Opens one duplex connection to the local sidecar per call.
 *     macPeer: The paired Mac to dial.
 *     ioDispatcher: The dispatcher the blocking socket work runs on.
 *     json: The codec for the request and response bodies.
 *     maxPages: The cap on pages one project listing drains.
 */
class TunnelingProjectsRestClient(
    connector: SidecarConnector,
    macPeer: MacPeer,
    ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
    private val json: Json = DEFAULT_JSON,
    private val maxPages: Int = MAX_PAGES,
) : ProjectsRestClient {
    private val exchange = SidecarHttpExchange(connector, macPeer, ioDispatcher, json)

    override suspend fun list(): List<ProjectInfo> {
        val projects = mutableListOf<ProjectInfo>()
        var cursor: String? = null
        repeat(maxPages) {
            val query = cursor?.let { "&cursor=${URLEncoder.encode(it, Charsets.UTF_8.name())}" }.orEmpty()
            val response = exchange.send("GET", "/v1/projects?limit=$PAGE_LIMIT$query", null)
            check(response.ok) { "the Mac returned HTTP ${response.code} listing projects" }
            val page = json.decodeFromString(ProjectPage.serializer(), response.body)
            projects += page.items.map { it.toInfo() }
            cursor = page.nextCursor ?: return projects
        }
        return projects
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
        val response = exchange.send("DELETE", "/v1/projects/$id", null)
        check(response.ok) { "the Mac rejected the project delete (HTTP ${response.code})" }
    }

    override suspend fun notes(id: String): NotesView {
        val response = exchange.send("GET", "/v1/projects/$id/notes", null)
        check(response.ok) { "the Mac returned HTTP ${response.code} loading project notes" }
        val wire = json.decodeFromString(NotesWire.serializer(), response.body)
        return NotesView(wire.notes.map { it.toInfo() }, wire.tokensUsed, wire.tokenCap)
    }

    override suspend fun editNote(
        id: String,
        content: String,
    ): NoteInfo {
        val body = buildJsonObject { put("content", content) }.toString()
        val response = exchange.send("PATCH", "/v1/notes/$id", body)
        check(response.ok) { "the Mac rejected the note edit (HTTP ${response.code})" }
        return json.decodeFromString(NoteWire.serializer(), response.body).toInfo()
    }

    override suspend fun deleteNote(id: String) {
        val response = exchange.send("DELETE", "/v1/notes/$id", null)
        check(response.ok) { "the Mac rejected the note delete (HTTP ${response.code})" }
    }

    private suspend fun project(
        method: String,
        path: String,
        body: String,
        what: String,
    ): ProjectInfo {
        val response = exchange.send(method, path, body)
        check(response.ok) { "the Mac rejected $what (HTTP ${response.code})" }
        return json.decodeFromString(ProjectWire.serializer(), response.body).toInfo()
    }

    private companion object {
        const val PAGE_LIMIT = 200

        /** The cap on pages one project listing drains. */
        const val MAX_PAGES = 50
        val DEFAULT_JSON =
            Json {
                ignoreUnknownKeys = true
                encodeDefaults = true
            }
    }
}

/** A [ProjectsRestClient] for an unpaired phone: nothing to list, and nothing to change. */
object StubProjectsRestClient : ProjectsRestClient {
    override suspend fun list(): List<ProjectInfo> = emptyList()

    override suspend fun create(name: String): ProjectInfo = unpaired()

    override suspend fun rename(
        id: String,
        name: String,
    ): ProjectInfo = unpaired()

    override suspend fun setInstructions(
        id: String,
        text: String?,
    ): ProjectInfo = unpaired()

    override suspend fun delete(id: String) = unpaired()

    override suspend fun notes(id: String): NotesView = NotesView()

    override suspend fun editNote(
        id: String,
        content: String,
    ): NoteInfo = unpaired()

    override suspend fun deleteNote(id: String) = unpaired()

    private fun unpaired(): Nothing = error("pair with your Mac to manage projects")
}

/**
 * The project client resolved against the pairing state on every call, for the same reason
 * as the pairing-aware chat clients: the ViewModel outlives a trip to the pairing screen.
 *
 * @property socketPath the in-process sidecar's control socket path.
 * @property macPeer reads the currently paired Mac, or null when unpaired.
 */
class PairingAwareProjectsRestClient(
    private val socketPath: String,
    private val macPeer: () -> MacPeer?,
) : ProjectsRestClient {
    /** The client this call runs against, for the pairing state right now. */
    fun delegate(): ProjectsRestClient =
        macPeer()?.let { TunnelingProjectsRestClient(LocalSocketConnector(socketPath), it) }
            ?: StubProjectsRestClient

    override suspend fun list(): List<ProjectInfo> = delegate().list()

    override suspend fun create(name: String): ProjectInfo = delegate().create(name)

    override suspend fun rename(
        id: String,
        name: String,
    ): ProjectInfo = delegate().rename(id, name)

    override suspend fun setInstructions(
        id: String,
        text: String?,
    ): ProjectInfo = delegate().setInstructions(id, text)

    override suspend fun delete(id: String) = delegate().delete(id)

    override suspend fun notes(id: String): NotesView = delegate().notes(id)

    override suspend fun editNote(
        id: String,
        content: String,
    ): NoteInfo = delegate().editNote(id, content)

    override suspend fun deleteNote(id: String) = delegate().deleteNote(id)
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
