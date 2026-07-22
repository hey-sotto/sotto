// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.sync

import com.doyledit.sotto.chat.ChatMessage
import com.doyledit.sotto.chat.Role
import com.doyledit.sotto.projects.Project
import com.doyledit.sotto.projects.ProjectsClient
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonPrimitive

/**
 * The production [ProjectsClient]: it reads the projects and the transcript straight out of
 * the [SyncMirror] instead of round-tripping to the Mac (docs/specs/sync.md section 1, the
 * design doc's offline-first mirror). This replaces the canned `StubProjectsClient`, so the
 * workspace finally renders the owner's real conversations, and it renders them from local
 * state, which is why the list is there before the link is.
 *
 * The rows are the sync entities of sync.md section 7, projected into the two shapes the
 * conversation UI already speaks:
 *
 *  - a `project` row becomes a [Project], newest first;
 *  - the `message` rows of every `chat` in a bucket become one flat transcript, oldest
 *    first, which is what the current single-conversation-per-project surface renders. A
 *    `tool` or `system` message is not rendered, matching [Role]'s two visible values.
 *
 * Arguments:
 *     mirror: The phone's mirror of the canonical store.
 */
class SyncProjectsClient(
    private val mirror: SyncMirror,
) : ProjectsClient {
    override suspend fun projects(): List<Project> =
        mirror.snapshot.value
            .live(SyncEntity.Project)
            .sortedByDescending { SyncChange.longField(it.fields, "created_at") }
            .map { record ->
                Project(
                    id = record.id,
                    name = string(record.fields, "name").orEmpty(),
                    instructions = string(record.fields, "instructions"),
                )
            }

    override suspend fun history(projectId: String?): List<ChatMessage> {
        val snapshot = mirror.snapshot.value
        val chatIds =
            snapshot
                .live(SyncEntity.Chat)
                .filter { string(it.fields, "project_id") == projectId }
                .map { it.id }
                .toSet()
        return snapshot
            .live(SyncEntity.Message)
            .filter { string(it.fields, "chat_id") in chatIds }
            .sortedWith(compareBy({ SyncChange.longField(it.fields, "created_at") }, { it.id }))
            .mapNotNull { record ->
                role(string(record.fields, "role"))?.let { role ->
                    ChatMessage(role = role, content = string(record.fields, "content").orEmpty())
                }
            }
    }

    /** The rendered role, or null for a `system` or `tool` message the transcript hides. */
    private fun role(wire: String?): Role? =
        when (wire) {
            "user" -> Role.User
            "assistant" -> Role.Assistant
            else -> null
        }

    private fun string(
        fields: JsonObject?,
        key: String,
    ): String? = fields?.get(key)?.jsonPrimitive?.contentOrNull
}
