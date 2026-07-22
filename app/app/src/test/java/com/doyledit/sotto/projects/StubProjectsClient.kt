// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.projects

import com.doyledit.sotto.chat.ChatMessage

/**
 * An empty [ProjectsClient] for the tests that do not exercise the workspace: it serves no
 * projects and no history, so a ViewModel under test opens on an empty "Recent" bucket
 * rather than fabricated conversations.
 *
 * It lives in the test source set on purpose. The production binding is
 * [com.doyledit.sotto.sync.SyncProjectsClient], which reads the owner's real projects and
 * transcripts out of the sync mirror; shipping a canned client next to it would only invite
 * wiring the wrong one.
 */
object StubProjectsClient : ProjectsClient {
    override suspend fun projects(): List<Project> = emptyList()

    override suspend fun history(projectId: String?): List<ChatMessage> = emptyList()
}
