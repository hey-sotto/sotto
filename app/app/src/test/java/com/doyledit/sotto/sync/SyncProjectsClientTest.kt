// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.sync

import com.doyledit.sotto.chat.Role
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The workspace reads projects and transcripts out of the mirror rather than from canned
 * data (docs/specs/sync.md sections 7.1 to 7.3). `test:ci`: mirror in, UI models out.
 */
class SyncProjectsClientTest {
    @Test
    fun `projects come back newest first with their instructions`() =
        runTest {
            val mirror = InMemorySyncMirror()
            mirror.applyBatch(
                listOf(
                    project("p1", name = "Planning", instructions = "Be terse.", createdAt = 10, seq = 1),
                    project("p2", name = "Home", createdAt = 20, seq = 2),
                ),
                nextCursor = 2,
            )

            val projects = SyncProjectsClient(mirror).projects()

            assertEquals(listOf("Home", "Planning"), projects.map { it.name })
            assertEquals("Be terse.", projects.last().instructions)
        }

    @Test
    fun `history flattens a project's chats into one transcript, oldest first`() =
        runTest {
            val mirror = InMemorySyncMirror()
            mirror.applyBatch(
                listOf(
                    project("p1", name = "Planning", createdAt = 1, seq = 1),
                    chat("c1", projectId = "p1", createdAt = 2, seq = 2),
                    chat("c2", projectId = "p1", createdAt = 3, seq = 3),
                    chat("other", projectId = null, createdAt = 4, seq = 4),
                    message("m2", chatId = "c2", role = "assistant", content = "second", createdAt = 30),
                    message("m1", chatId = "c1", role = "user", content = "first", createdAt = 20),
                    message("m0", chatId = "other", role = "user", content = "elsewhere", createdAt = 10),
                ),
                nextCursor = 7,
            )

            val history = SyncProjectsClient(mirror).history("p1")

            assertEquals(listOf("first", "second"), history.map { it.content })
            assertEquals(listOf(Role.User, Role.Assistant), history.map { it.role })
        }

    @Test
    fun `the project-less Recent bucket holds the chats that belong to no project`() =
        runTest {
            val mirror = InMemorySyncMirror()
            mirror.applyBatch(
                listOf(
                    chat("c1", projectId = null, createdAt = 1, seq = 1),
                    message("m1", chatId = "c1", role = "user", content = "loose", createdAt = 2),
                ),
                nextCursor = 2,
            )

            assertEquals(listOf("loose"), SyncProjectsClient(mirror).history(null).map { it.content })
        }

    @Test
    fun `a tool message is not rendered in the transcript`() =
        runTest {
            val mirror = InMemorySyncMirror()
            mirror.applyBatch(
                listOf(
                    chat("c1", projectId = null, createdAt = 1, seq = 1),
                    message("m1", chatId = "c1", role = "tool", content = "{\"ok\":true}", createdAt = 2),
                ),
                nextCursor = 2,
            )

            assertTrue(SyncProjectsClient(mirror).history(null).isEmpty())
        }

    @Test
    fun `a deleted chat takes its messages out of the transcript`() =
        runTest {
            val mirror = InMemorySyncMirror()
            mirror.applyBatch(
                listOf(
                    chat("c1", projectId = null, createdAt = 1, seq = 1),
                    message("m1", chatId = "c1", role = "user", content = "gone", createdAt = 2),
                ),
                nextCursor = 2,
            )
            mirror.applyBatch(
                listOf(SyncChange(SyncEntity.Chat, "c1", SyncOp.Delete, updatedAt = 99, updatedBy = "mac", seq = 3)),
                nextCursor = 3,
            )

            assertTrue(SyncProjectsClient(mirror).history(null).isEmpty())
        }

    private fun project(
        id: String,
        name: String,
        instructions: String = "",
        createdAt: Long,
        seq: Long,
    ) = SyncChange(
        entity = SyncEntity.Project,
        id = id,
        op = SyncOp.Upsert,
        updatedAt = createdAt,
        updatedBy = "mac",
        seq = seq,
        fields =
            buildJsonObject {
                put("name", name)
                put("instructions", instructions)
                put("created_at", createdAt)
            },
    )

    private fun chat(
        id: String,
        projectId: String?,
        createdAt: Long,
        seq: Long,
    ) = SyncChange(
        entity = SyncEntity.Chat,
        id = id,
        op = SyncOp.Upsert,
        updatedAt = createdAt,
        updatedBy = "mac",
        seq = seq,
        fields =
            buildJsonObject {
                put("project_id", projectId)
                put("title", "Chat")
                put("created_at", createdAt)
            },
    )

    private fun message(
        id: String,
        chatId: String,
        role: String,
        content: String,
        createdAt: Long,
    ) = SyncChange(
        entity = SyncEntity.Message,
        id = id,
        op = SyncOp.Upsert,
        updatedAt = createdAt,
        updatedBy = "mac",
        // The message rows arrive after their chat, so ordering by created_at is enough here.
        seq = createdAt,
        fields =
            buildJsonObject {
                put("chat_id", chatId)
                put("role", role)
                put("content", content)
                put("created_at", createdAt)
            },
    )
}
