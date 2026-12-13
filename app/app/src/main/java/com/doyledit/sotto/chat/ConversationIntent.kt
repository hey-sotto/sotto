// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

/**
 * User intents for the conversation screen. The UI sends these down; the ViewModel
 * is the only place that mutates state in response (unidirectional data flow).
 */
sealed interface ConversationIntent {
    /** The composer text changed. */
    data class InputChanged(val text: String) : ConversationIntent

    /** The user asked to send the current draft. [voice] marks a spoken (voice-mode) turn,
     * so the reply uses the server's plain, brief spoken persona. [turnId] is the id a voice
     * surface minted for this spoken turn (sent as `X-Sotto-Turn-Id`, so the surface can tell its
     * own turn's tool confirmations apart); a typed send has none. [rawTranscript] is the
     * recognizer's corrected raw text of a spoken turn, which the phone's fast path matches
     * (never the punctuated draft); a typed send and the composer's dictation have none. */
    data class Send(
        val voice: Boolean = false,
        val turnId: String? = null,
        val rawTranscript: String? = null,
    ) : ConversationIntent

    /** Flip the "Think harder" toggle for the next typed turn; it resets after that send. */
    data object ToggleThink : ConversationIntent

    /** Retry the last turn (or load) after a failure, without retyping. */
    data object Retry : ConversationIntent

    /**
     * What the owner does with a failed drawer action's banner ([ConversationUiState.actionError]).
     * [ChatOrganizer] routes it with the other drawer actions.
     */
    sealed interface ActionBanner : Organize

    /** Run the drawer action that failed (a pin, move, rename...) again; never a turn. */
    data object RetryAction : ActionBanner

    /** Close a failed drawer action's banner without running it again. */
    data object DismissActionError : ActionBanner

    /** Re-check the link to the Mac now, rather than waiting out the reconnect backoff. */
    data object Reconnect : ConversationIntent

    /** Load the project list and the selected bucket's history (fired on first show). */
    data object LoadWorkspace : ConversationIntent

    /** Select a project by id, or the project-less "Recent" bucket with `null`. */
    data class SelectProject(val id: String?) : ConversationIntent

    /**
     * Open an existing chat by id, loading its transcript and binding later sends to it, under
     * [projectId] when the caller knows the chat's project (a project screen's note group), else
     * under the project the drawer's listing names.
     */
    data class SelectChat(val id: String, val projectId: String? = null) : ConversationIntent

    /**
     * Start a new conversation bound to no chat. Nothing is created on the Mac until the
     * first send, which creates the chat for the conversation to adopt (issue #444).
     */
    data object NewChat : ConversationIntent

    /** Delete a chat on the Mac and drop it from the recents. */
    data class DeleteChat(val id: String) : ConversationIntent

    /** Rename a chat on the Mac; a blank title clears it. */
    data class RenameChat(val id: String, val title: String) : ConversationIntent

    /**
     * The drawer started to open (menu button or swipe). The drawer's projects and chats are
     * read again, so a project or chat made on the Mac (or a voice command the overlay just
     * started) shows without leaving the screen; a failed read keeps the last good list.
     */
    data object DrawerOpened : ConversationIntent

    /** A change to the projects themselves, handled by [ChatOrganizer]. */
    sealed interface ProjectChange : ConversationIntent

    /** Create a project named [name] (trimmed) from the drawer, then read the projects again. */
    data class CreateProject(val name: String) : ProjectChange

    /**
     * Start a new conversation inside a project: unbound like New chat, but its first send
     * names [projectId], so the Mac creates the chat there.
     */
    data class NewChatInProject(val projectId: String) : ProjectChange

    /**
     * A project was renamed or its instructions changed on the project screen: read the
     * projects (and chats) again through the drawer's ordered reads.
     */
    data object ProjectsChanged : ProjectChange

    /**
     * A project is gone (deleted on the project screen, or found missing there). The projects
     * and chats are read again, and a conversation in that project starts over as a New chat,
     * since its chat went with the project.
     */
    data class ProjectDeleted(val projectId: String) : ProjectChange

    /** A change to how a chat is organized (pin, keep, move, share), handled by [ChatOrganizer]. */
    sealed interface Organize : ConversationIntent

    /**
     * Pin or unpin a chat. Pinning a hidden voice chat also keeps it, since the Pinned section
     * lists only chats that are not hidden and a pinned hidden chat would show nowhere.
     */
    data class PinChat(val id: String, val pinned: Boolean) : Organize

    /** Keep a hidden voice chat: it moves into the list for good (`hidden = false`). */
    data class KeepChat(val id: String) : Organize

    /**
     * Move a chat into a project, or out of every project with a null [projectId] ("No
     * project"), which the ViewModel sends as the default project's id.
     */
    data class MoveChat(val id: String, val projectId: String?) : Organize

    /** Make a chat in a project shared (it feeds the project's notes) or private. */
    data class SetShared(val id: String, val shared: Boolean) : Organize

    /** The owner said yes to the pending [ConversationUiState.notesRemoval]: make that change. */
    data object ConfirmNotesRemoval : Organize

    /** The owner said no to the pending [ConversationUiState.notesRemoval]: change nothing. */
    data object CancelNotesRemoval : Organize
}
