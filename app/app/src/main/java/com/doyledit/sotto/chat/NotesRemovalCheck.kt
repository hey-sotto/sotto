// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import com.doyledit.sotto.projects.ProjectsRestClient
import com.doyledit.sotto.projects.RestHttpException
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch

/**
 * Decides whether a Make private or Move needs the owner's yes first ([NotesRemoval]): it does
 * when the chat is shared and has written notes, since the Mac removes them from the project the
 * moment the chat stops feeding it, owner-edited ones too. A private chat has no live notes and
 * a shared chat with none loses nothing, so both change at once. Notes that cannot be counted (a
 * failed read) still ask, with no count; a Mac with no notes route has none to lose.
 *
 * Arguments:
 *     projectsClient: Reads the project's notes, to count the chat's.
 *     state: The ViewModel's state holder, where the question is put.
 *     scope: The ViewModel's coroutine scope.
 */
internal class NotesRemovalCheck(
    private val projectsClient: ProjectsRestClient,
    private val state: MutableStateFlow<ConversationUiState>,
    private val scope: CoroutineScope,
) {
    /**
     * Make [intent] for chat [id] through [apply] at once, or put it up for the owner's yes when
     * it would remove notes.
     *
     * Arguments:
     *     id: The chat the change is for.
     *     intent: The Make private or Move.
     *     apply: Makes the change with no question asked.
     */
    fun askOrApply(
        id: String,
        intent: ConversationIntent.Organize,
        apply: (ConversationIntent.Organize) -> Unit,
    ) {
        val chat = state.value.chats.firstOrNull { it.id == id }
        val projectId = chat?.projectId?.takeIf { chat.shared }
        if (projectId == null) {
            apply(intent)
            return
        }
        scope.launch {
            val count = countNotes(projectId, id)
            if (count == 0) {
                apply(intent)
            } else {
                val name = state.value.drawerProjects.firstOrNull { it.id == projectId }?.name
                state.update { it.copy(notesRemoval = NotesRemoval(intent, name, count)) }
            }
        }
    }

    /** How many live notes [chatId] wrote into [projectId], or null when they cannot be read. */
    private suspend fun countNotes(
        projectId: String,
        chatId: String,
    ): Int? =
        runCatching { projectsClient.notes(projectId).notes.count { it.chatId == chatId } }
            .getOrElse { failure ->
                if (failure is CancellationException) throw failure
                // A 404 is a Mac with no notes, or a project already gone (the change then
                // fails on its own): there is nothing to warn about.
                if (failure is RestHttpException && failure.status == HTTP_NOT_FOUND) 0 else null
            }

    private companion object {
        const val HTTP_NOT_FOUND = 404
    }
}
