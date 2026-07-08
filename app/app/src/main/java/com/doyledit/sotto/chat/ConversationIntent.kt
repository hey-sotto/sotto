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
     * so the reply uses the server's plain, brief spoken persona. */
    data class Send(val voice: Boolean = false) : ConversationIntent

    /** Retry the last turn (or load) after a failure, without retyping. */
    data object Retry : ConversationIntent

    /** Load the project list and the selected bucket's history (fired on first show). */
    data object LoadWorkspace : ConversationIntent

    /** Select a project by id, or the project-less "Recent" bucket with `null`. */
    data class SelectProject(val id: String?) : ConversationIntent

    /** Start a fresh, empty conversation in the current bucket. */
    data object NewChat : ConversationIntent
}
