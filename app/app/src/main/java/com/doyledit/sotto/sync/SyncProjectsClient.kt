// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.sync

import com.doyledit.sotto.chat.ChatMessage
import com.doyledit.sotto.projects.Project
import com.doyledit.sotto.projects.ProjectsClient
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonPrimitive

/**
 * The production [ProjectsClient]: it reads the projects straight out of
 * the [SyncMirror] instead of round-tripping to the Mac (docs/specs/sync.md section 1, the
 * design doc's offline-first mirror). This replaces the canned `StubProjectsClient`, so the
 * workspace finally renders the owner's real projects from local state, which is why the
 * list is there before the link is.
 *
 * A `project` row (sync.md section 7) becomes a [Project], newest first.
 * Messages are not projected here: a transcript belongs to one chat, never to a bucket.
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

    /**
     * A bucket has no transcript of its own: the conversation shows one chat, loaded through
     * [com.doyledit.sotto.chat.ChatManager] once the owner opens it, and a launch is unbound
     * until then. Merging the chats of a bucket would show another chat's messages as the
     * open conversation (issue #446).
     */
    override suspend fun history(projectId: String?): List<ChatMessage> = emptyList()

    private fun string(
        fields: JsonObject?,
        key: String,
    ): String? = fields?.get(key)?.jsonPrimitive?.contentOrNull
}
