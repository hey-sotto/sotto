// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.projects

import com.doyledit.sotto.chat.ChatMessage

/**
 * Reads the canonical project list and a project's conversation history from the Mac
 * orchestrator (docs/specs/data-and-rest.md sections 4.2, 4.5, 4.7) over the iroh
 * sidecar.
 *
 * The [com.doyledit.sotto.chat.ConversationViewModel] depends only on this narrow
 * interface, not on the transport. The real implementation will call the loopback HTTP
 * proxy the sidecar exposes (docs/specs/transport.md) and flatten a project's chats
 * into one transcript for the current single-conversation-per-project surface; tests
 * supply a fake, and [StubProjectsClient] serves canned data until the transport lands.
 */
interface ProjectsClient {
    /**
     * Lists the owner's projects, most recent first.
     *
     * @return the projects, or an empty list when none exist.
     */
    suspend fun projects(): List<Project>

    /**
     * Loads the conversation history for a bucket, oldest first, ready to render as a
     * transcript. The production client returns none: a transcript belongs to one chat,
     * loaded when the owner opens it, so a launch never shows a merge across chats.
     *
     * @param projectId the project whose history to load, or `null` for the project-less
     *     "Recent" bucket.
     * @return the messages, oldest first, or an empty list when the bucket is empty.
     */
    suspend fun history(projectId: String?): List<ChatMessage>
}
