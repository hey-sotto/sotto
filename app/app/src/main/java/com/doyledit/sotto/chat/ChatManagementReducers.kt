// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

// The pure reducers for the drawer's chat-management actions (issue #227): loading the
// real chat list, and recording a create, delete, or rename after the Mac confirms it.
// They live apart from ConversationUiState's streaming and project reducers so each file
// stays small and single-purpose.

/**
 * Folds a freshly loaded chat list onto the state. The visible transcript, selection,
 * and composer draft are untouched, so a refresh does not disturb the open conversation.
 *
 * @param state the current state.
 * @param chats the chats returned by the Mac, most recent first.
 * @return the next state.
 */
fun reduceChatsLoaded(
    state: ConversationUiState,
    chats: List<Chat>,
): ConversationUiState = state.copy(chats = chats)

/**
 * Records a newly created chat into the recents (most recent first) without touching the
 * selection or the visible transcript. Used when the create round-trip resolves after the
 * user has already navigated to a different chat, so the fresh chat still appears in the
 * drawer but does not steal focus.
 *
 * @param state the current state.
 * @param chat the chat the Mac just created.
 * @return the next state.
 */
fun reduceChatRecorded(
    state: ConversationUiState,
    chat: Chat,
): ConversationUiState = state.copy(chats = listOf(chat) + state.chats.filterNot { it.id == chat.id })

/**
 * Records a newly created chat: it becomes the first (most recent) recent and the open
 * chat, with an empty transcript ready for the first turn.
 *
 * @param state the current state, whose transcript was already cleared for the new chat.
 * @param chat the chat the Mac just created.
 * @return the next state.
 */
fun reduceChatCreated(
    state: ConversationUiState,
    chat: Chat,
): ConversationUiState =
    reduceChatRecorded(state, chat).copy(
        selectedChatId = chat.id,
        messages = emptyList(),
    )

/**
 * Removes a deleted chat from the recents. When it was the open chat, the transcript is
 * cleared and the selection falls back to an unsaved New chat (the empty bucket).
 *
 * @param state the current state.
 * @param id the id of the chat that was deleted on the Mac.
 * @return the next state.
 */
fun reduceChatDeleted(
    state: ConversationUiState,
    id: String,
): ConversationUiState {
    val remaining = state.chats.filterNot { it.id == id }
    return if (state.selectedChatId == id) {
        // Deleting the open chat cancels its in-flight turn, so clear the streaming flag
        // too (as create and select do); otherwise the fresh New chat view stays disabled.
        state.copy(
            chats = remaining,
            selectedChatId = null,
            messages = emptyList(),
            input = "",
            isStreaming = false,
        )
    } else {
        state.copy(chats = remaining)
    }
}

/**
 * Applies a rename to the matching recent, leaving every other chat and the transcript
 * untouched.
 *
 * @param state the current state.
 * @param chat the renamed chat as the Mac returned it.
 * @return the next state.
 */
fun reduceChatRenamed(
    state: ConversationUiState,
    chat: Chat,
): ConversationUiState = state.copy(chats = state.chats.map { if (it.id == chat.id) chat else it })
