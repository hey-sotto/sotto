// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

// The pure reducers for the drawer's chat-management actions (issue #227): loading the
// real chat list, starting a new conversation, opening a chat, and recording a delete or
// rename after the Mac confirms it.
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
 * Starts a new conversation: the transcript, draft, error, and in-flight turn are cleared and
 * the conversation is bound to no chat. Nothing is created on the Mac here; the first send
 * creates the chat, the Mac titles it, and the conversation adopts its ids (issue #444), so
 * New chat never leaves an empty row behind.
 *
 * @param state the current state.
 * @return the next state.
 */
fun reduceNewChat(state: ConversationUiState): ConversationUiState =
    state.copy(
        messages = emptyList(),
        input = "",
        error = null,
        isStreaming = false,
        selectedChatId = null,
        selectedChatProjectId = null,
    )

/**
 * Opens a chat from the drawer and binds the conversation to it, under the project the
 * listing names, so the next send appends to that chat (issue #444). The transcript is left
 * as it is until the chat's messages load.
 *
 * @param state the current state.
 * @param id the chat to open.
 * @return the next state.
 */
fun reduceChatSelected(
    state: ConversationUiState,
    id: String,
): ConversationUiState =
    state.copy(
        selectedChatId = id,
        selectedChatProjectId = state.chats.firstOrNull { it.id == id }?.projectId,
        error = null,
        isStreaming = false,
    )

/**
 * Removes a deleted chat from the recents. When it was the open chat, the transcript is
 * cleared and the conversation falls back to an unbound New chat, so the next send starts
 * a new chat on the Mac.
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
            selectedChatProjectId = null,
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
