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
}
