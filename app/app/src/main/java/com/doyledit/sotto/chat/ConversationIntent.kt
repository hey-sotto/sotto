// SPDX-License-Identifier: AGPL-3.0-or-later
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
     * own turn's tool confirmations apart); a typed send has none. */
    data class Send(val voice: Boolean = false, val turnId: String? = null) : ConversationIntent

    /** Retry the last turn (or load) after a failure, without retyping. */
    data object Retry : ConversationIntent

    /** Re-check the link to the Mac now, rather than waiting out the reconnect backoff. */
    data object Reconnect : ConversationIntent

    /** Load the project list and the selected bucket's history (fired on first show). */
    data object LoadWorkspace : ConversationIntent

    /** Select a project by id, or the project-less "Recent" bucket with `null`. */
    data class SelectProject(val id: String?) : ConversationIntent

    /** Open an existing chat by id, loading its transcript and binding later sends to it. */
    data class SelectChat(val id: String) : ConversationIntent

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
     * The drawer started to open (menu button or swipe). The drawer's projects are read again,
     * so a project created or renamed on the Mac shows without leaving the screen; a failed
     * read keeps the last good list.
     */
    data object DrawerOpened : ConversationIntent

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
}
