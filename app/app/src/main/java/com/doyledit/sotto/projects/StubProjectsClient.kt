// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.projects

import com.doyledit.sotto.chat.ChatMessage

/**
 * A placeholder [ProjectsClient] until the real iroh transport-backed projects and
 * chats client lands. It serves no canned projects or history, so the app opens on an
 * empty "Recent" bucket rather than fabricated conversations. It mirrors
 * [com.doyledit.sotto.chat.StubChatCompletionsClient]: swapping in the real client
 * changes nothing upstream.
 */
object StubProjectsClient : ProjectsClient {
    override suspend fun projects(): List<Project> = emptyList()

    override suspend fun history(projectId: String?): List<ChatMessage> = emptyList()
}
