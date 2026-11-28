// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.sync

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
    fun `an unbound launch shows no transcript, however many project-less chats the mirror holds`() =
        runTest {
            val mirror = InMemorySyncMirror()
            mirror.applyBatch(
                listOf(
                    chat("c1", projectId = null, createdAt = 1, seq = 1),
                    chat("c2", projectId = null, createdAt = 2, seq = 2),
                    message("m1", chatId = "c1", role = "user", content = "first chat", createdAt = 10),
                    message("m2", chatId = "c2", role = "user", content = "second chat", createdAt = 20),
                ),
                nextCursor = 4,
            )

            assertTrue(SyncProjectsClient(mirror).history(null).isEmpty())
        }

    @Test
    fun `a project bucket does not merge its chats into one transcript either`() =
        runTest {
            val mirror = InMemorySyncMirror()
            mirror.applyBatch(
                listOf(
                    project("p1", name = "Planning", createdAt = 1, seq = 1),
                    chat("c1", projectId = "p1", createdAt = 2, seq = 2),
                    chat("c2", projectId = "p1", createdAt = 3, seq = 3),
                    message("m1", chatId = "c1", role = "user", content = "first", createdAt = 20),
                    message("m2", chatId = "c2", role = "assistant", content = "second", createdAt = 30),
                ),
                nextCursor = 5,
            )

            assertTrue(SyncProjectsClient(mirror).history("p1").isEmpty())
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
