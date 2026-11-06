// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import com.doyledit.sotto.projects.ProjectInfo
import com.doyledit.sotto.projects.ProjectsRestClient
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch

/**
 * The drawer's chat organization (pin, keep, move, share) and the project list it groups
 * chats under, split out of [ConversationViewModel] beside [ChatManager]. Every change goes
 * through [ChatManager.update], so it shares the list's read ordering and is followed by a
 * fresh read.
 *
 * The projects come from the Mac's REST listing ([ProjectsRestClient]), the only source that
 * marks the default project: the drawer never shows it as a project, and a move to "No
 * project" names its id (a move never sends a null project).
 *
 * Arguments:
 *     projectsClient: The Mac's project listing, resolved against the pairing state.
 *     chatManager: Applies each change and re-reads the list.
 *     state: The ViewModel's state holder.
 *     scope: The ViewModel's coroutine scope.
 */
internal class ChatOrganizer(
    private val projectsClient: ProjectsRestClient,
    private val chatManager: ChatManager,
    private val state: MutableStateFlow<ConversationUiState>,
    private val scope: CoroutineScope,
) {
    /** Apply one organization intent. */
    fun onIntent(intent: ConversationIntent.Organize) {
        when (intent) {
            is ConversationIntent.PinChat -> pin(intent.id, intent.pinned)
            is ConversationIntent.KeepChat -> chatManager.update(intent.id, hidden = false)
            is ConversationIntent.MoveChat -> move(intent.id, intent.projectId)
            is ConversationIntent.SetShared -> chatManager.update(intent.id, shared = intent.shared)
        }
    }

    /**
     * Refresh the drawer's projects. A failure is quiet: the drawer then lists every chat whose
     * project it does not know under Recents rather than showing nothing.
     */
    fun loadProjects() {
        scope.launch { readProjectsOrNull() }
    }

    private fun pin(
        id: String,
        pinned: Boolean,
    ) {
        // Pinning a hidden voice chat keeps it too: Pinned lists only chats that are not
        // hidden, so a pinned hidden chat would show nowhere.
        val hidden = state.value.chats.firstOrNull { it.id == id }?.hidden == true
        chatManager.update(id, pinned = pinned, hidden = if (pinned && hidden) false else null)
    }

    private fun move(
        id: String,
        projectId: String?,
    ) {
        if (projectId != null) {
            chatManager.update(id, projectId = projectId)
            return
        }
        // "No project" is the default project, named by its real id. When the projects have not
        // been read yet (or the read failed), read them once more before giving up.
        scope.launch {
            val defaultId =
                defaultProjectId(state.value.drawerProjects) ?: readProjectsOrNull()?.let(::defaultProjectId)
            if (defaultId == null) {
                state.update { it.copy(error = MOVE_NO_DEFAULT) }
            } else {
                chatManager.update(id, projectId = defaultId)
            }
        }
    }

    private fun defaultProjectId(projects: List<ProjectInfo>): String? = projects.firstOrNull { it.isDefault }?.id

    private suspend fun readProjectsOrNull(): List<ProjectInfo>? =
        runCatching { projectsClient.list() }
            .onFailure { if (it is CancellationException) throw it }
            .getOrNull()
            ?.also { projects -> state.update { it.copy(drawerProjects = projects) } }
}
