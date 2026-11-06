// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import com.doyledit.sotto.projects.MacNotPairedException
import com.doyledit.sotto.projects.ProjectInfo
import com.doyledit.sotto.projects.ProjectsRestClient
import com.doyledit.sotto.projects.isReservedProjectName
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch

/**
 * The drawer's chat organization (pin, keep, move, share), the project list it groups chats
 * under, and the phone's project changes (create, a new chat inside a project, a project renamed
 * or deleted on the project screen), split out of [ConversationViewModel] beside [ChatManager]. Every change goes
 * through [ChatManager.update], so it shares the list's read ordering and is followed by a
 * fresh read.
 *
 * The projects come from the Mac's REST listing ([ProjectsRestClient]), the only source that
 * marks the default project: the drawer never shows it as a project, and a move to "No
 * project" names its id (a move never sends a null project).
 *
 * Make private and Move on a shared chat that has notes ask first ([NotesRemoval]), since the
 * Mac removes the notes that chat wrote the moment it stops feeding the project. A failed change
 * goes to the [ChatManager]'s failures, whose Retry runs that change again.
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
    // Make private and Move on a shared chat that wrote notes ask the owner first.
    private val notesCheck = NotesRemovalCheck(projectsClient, state, scope)

    /** Apply one organization intent. */
    fun onIntent(intent: ConversationIntent.Organize) {
        when (intent) {
            is ConversationIntent.PinChat -> pin(intent.id, intent.pinned)
            is ConversationIntent.KeepChat -> chatManager.update(ChatChange.KEEP, intent.id, hidden = false)
            is ConversationIntent.MoveChat -> notesCheck.askOrApply(intent.id, intent, ::apply)
            is ConversationIntent.SetShared ->
                if (intent.shared) apply(intent) else notesCheck.askOrApply(intent.id, intent, ::apply)
            ConversationIntent.ConfirmNotesRemoval -> {
                val pending = state.value.notesRemoval ?: return
                state.update { it.copy(notesRemoval = null) }
                apply(pending.intent)
            }
            ConversationIntent.CancelNotesRemoval -> state.update { it.copy(notesRemoval = null) }
            is ConversationIntent.ActionBanner -> chatManager.failures.onIntent(intent)
        }
    }

    /** Make a move or a share change, with no question asked. */
    private fun apply(intent: ConversationIntent.Organize) {
        when (intent) {
            is ConversationIntent.MoveChat -> move(intent.id, intent.projectId)
            is ConversationIntent.SetShared ->
                chatManager.update(
                    if (intent.shared) ChatChange.SHARE else ChatChange.MAKE_PRIVATE,
                    intent.id,
                    shared = intent.shared,
                )
            else -> onIntent(intent)
        }
    }

    /** Apply one change to the projects themselves. */
    fun onProjectChange(intent: ConversationIntent.ProjectChange) {
        when (intent) {
            is ConversationIntent.CreateProject -> create(intent.name)
            is ConversationIntent.NewChatInProject -> chatManager.startNew(intent.projectId)
            ConversationIntent.ProjectsChanged -> refreshLists()
            is ConversationIntent.ProjectDeleted -> deleted(intent.projectId)
        }
    }

    // Project reads are ordered like chat reads, so a slow read never lands over a newer one.
    private val reads = OrderedListReads()

    /**
     * Refresh the drawer's projects (on workspace load and each time the drawer opens). A
     * failure is quiet and keeps the last good list; with no list at all the drawer lists every
     * chat whose project it does not know under Recents rather than showing nothing.
     */
    fun loadProjects() {
        scope.launch { readProjects() }
    }

    /**
     * Read the projects and the chats again, each through its own ordered reads, quietly (the
     * drawer opening, or a project changed on the project screen): a failed read keeps the last
     * good list and raises no banner.
     */
    fun refreshLists() {
        loadProjects()
        chatManager.refresh()
    }

    /**
     * Create a project on the Mac, then read the projects again so the drawer lists it. The
     * default project's own name is refused here as in the name dialog: the drawer would hide it.
     */
    private fun create(name: String) {
        val trimmed = name.trim()
        if (trimmed.isEmpty() || isReservedProjectName(trimmed)) return
        scope.launch {
            runCatching { projectsClient.create(trimmed) }
                .onSuccess {
                    chatManager.failures.succeeded(ChatChange.CREATE_PROJECT, trimmed)
                    readProjects()
                }
                .onFailure { failure ->
                    val again = { create(trimmed) }
                    chatManager.failures.failed(failure, ChatChange.CREATE_PROJECT, trimmed, again)
                }
        }
    }

    /**
     * A project is gone: its chats went with it on the Mac (data-and-rest.md 4.12), so a
     * conversation in it (bound to one of its chats, or a new chat started in it) starts over as
     * a New chat, and both lists are read again.
     */
    private fun deleted(projectId: String) {
        if (state.value.selectedChatProjectId == projectId) chatManager.startNew()
        refreshLists()
    }

    private fun pin(
        id: String,
        pinned: Boolean,
    ) {
        // Pinning a hidden voice chat keeps it too: Pinned lists only chats that are not
        // hidden, so a pinned hidden chat would show nowhere.
        val hidden = state.value.chats.firstOrNull { it.id == id }?.hidden == true
        chatManager.update(
            if (pinned) ChatChange.PIN else ChatChange.UNPIN,
            id,
            pinned = pinned,
            hidden = if (pinned && hidden) false else null,
        )
    }

    private fun move(
        id: String,
        projectId: String?,
    ) {
        if (projectId != null) {
            chatManager.update(ChatChange.MOVE, id, projectId = projectId)
            return
        }
        // "No project" is the default project, named by its real id. When the projects have not
        // been read yet (or the read failed), read them once more before giving up.
        scope.launch {
            val defaultId =
                defaultProjectId(state.value.drawerProjects) ?: run {
                    readProjects()
                    defaultProjectId(state.value.drawerProjects)
                }
            if (defaultId == null) {
                val again = { move(id, null) }
                chatManager.failures.failed(null, ChatChange.MOVE, id, again, message = MOVE_NO_DEFAULT)
            } else {
                chatManager.update(ChatChange.MOVE, id, projectId = defaultId)
            }
        }
    }

    /**
     * Read the projects into the state. A failed read is dropped and the state keeps its list;
     * an unpaired phone has no projects at all, so its list is emptied.
     */
    private suspend fun readProjects() {
        val list: suspend () -> List<ProjectInfo> = {
            try {
                projectsClient.list()
            } catch (ignored: MacNotPairedException) {
                emptyList()
            }
        }
        runCatching {
            reads.read(list) { projects -> state.update { it.copy(drawerProjects = projects) } }
        }.onFailure { if (it is CancellationException) throw it }
    }
}

/** The default project's id, which a move to "No project" names, or null when none is listed. */
private fun defaultProjectId(projects: List<ProjectInfo>): String? = projects.firstOrNull { it.isDefault }?.id
