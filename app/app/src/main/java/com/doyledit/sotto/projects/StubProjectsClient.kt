// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.projects

import com.doyledit.sotto.chat.ChatMessage
import com.doyledit.sotto.chat.Role

/**
 * A placeholder [ProjectsClient] that serves a couple of canned projects and their
 * histories so the picker and per-project transcript render before the real iroh
 * transport lands. It mirrors [com.doyledit.sotto.chat.StubChatCompletionsClient]:
 * swapping in the real client changes nothing upstream.
 */
object StubProjectsClient : ProjectsClient {
    private val projects =
        listOf(
            Project(id = "planning", name = "Planning Work", instructions = "Be concise."),
            Project(id = "home", name = "Home"),
        )

    private val histories: Map<String?, List<ChatMessage>> =
        mapOf(
            null to
                listOf(
                    ChatMessage(Role.User, "What time is it in Tokyo?"),
                    ChatMessage(Role.Assistant, "It is early evening there."),
                ),
            "planning" to
                listOf(
                    ChatMessage(Role.User, "What's left before the launch?"),
                    ChatMessage(Role.Assistant, "Copy review, the pricing page, and final QA."),
                ),
            "home" to
                listOf(
                    ChatMessage(Role.User, "Add milk to the list."),
                    ChatMessage(Role.Assistant, "Added milk."),
                ),
        )

    override suspend fun projects(): List<Project> = projects

    override suspend fun history(projectId: String?): List<ChatMessage> = histories[projectId].orEmpty()
}
