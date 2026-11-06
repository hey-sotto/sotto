// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.projects

import com.doyledit.sotto.chat.ConversationIntent

/**
 * The conversation intents a project screen effect becomes. The conversation owns the chat a
 * turn goes to, so the project screen never sends a turn itself: it hands the conversation the
 * same intents the drawer would send.
 *
 * Arguments:
 *     effect: The project screen's effect.
 *
 * Returns: The intents for the conversation, in order.
 */
fun conversationIntents(effect: ProjectEffect): List<ConversationIntent> =
    when (effect) {
        // The same path a drawer chat takes, bound under this project.
        is ProjectEffect.OpenChat -> listOf(ConversationIntent.SelectChat(effect.chatId, effect.projectId))
        is ProjectEffect.NewChat -> listOf(ConversationIntent.NewChatInProject(effect.projectId))
        ProjectEffect.ProjectsChanged -> listOf(ConversationIntent.ProjectsChanged)
        is ProjectEffect.Gone -> listOf(ConversationIntent.ProjectDeleted(effect.projectId))
    }

/** Whether an effect takes the owner off the project screen, back to the conversation. */
val ProjectEffect.leavesScreen: Boolean
    get() = this !is ProjectEffect.ProjectsChanged
