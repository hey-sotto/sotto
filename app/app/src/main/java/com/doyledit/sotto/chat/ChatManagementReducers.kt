// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

// The pure reducers for the drawer's chat-management actions (issue #227): loading the
// real chat list, starting a new conversation, opening a chat, and recording a delete or
// rename after the Mac confirms it.
// They live apart from ConversationUiState's streaming and project reducers so each file
// stays small and single-purpose.

/** What the conversation says when its bound chat is gone from the Mac (issue #444). */
const val CHAT_GONE_NOTICE: String =
    "That chat is no longer on your Mac. Your message wasn't sent; send it again to start a new chat."

/**
 * What the conversation says when the first turn of a new chat started inside a project finds
 * that project gone from the Mac: there was no chat yet, so it is the project that is missing.
 */
const val PROJECT_GONE_NOTICE: String =
    "That project is no longer on your Mac. Your message wasn't sent; send it again to start a new chat."

/**
 * Whether [error] says the turn's chat or project is gone. Neither is retried: the message is
 * already back in the composer, and sending it again starts a new chat.
 */
fun isGoneNotice(error: String?): Boolean = error == CHAT_GONE_NOTICE || error == PROJECT_GONE_NOTICE

/**
 * What the conversation says when a chat cannot be moved to "No project" because the Mac named
 * no default project. A move never sends a null project (it would mean something else on an
 * older Mac), so nothing is sent.
 */
const val MOVE_NO_DEFAULT: String = "Could not move that chat: your Mac did not list its default project."

/** What the conversation says when a chat opened from the drawer could not be loaded. */
const val CHAT_LOAD_FAILED: String = "Could not load that chat"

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
 * A new chat started inside a project keeps that project, so its first send names it and the
 * Mac creates the chat there.
 *
 * @param state the current state.
 * @param projectId the project the new chat starts in, or null for no project.
 * @return the next state.
 */
fun reduceNewChat(
    state: ConversationUiState,
    projectId: String? = null,
): ConversationUiState =
    state.copy(
        messages = emptyList(),
        input = "",
        error = null,
        isStreaming = false,
        selectedChatId = null,
        selectedChatProjectId = projectId,
        loadingChatId = null,
        thinkNext = false,
    )

/**
 * Opens a chat from the drawer and binds the conversation to it, under the project the
 * listing names, so the next send appends to that chat (issue #444). The previous transcript
 * is cleared at once and sending is blocked ([ConversationUiState.loadingChatId]) until the
 * chat's own messages load, so a send can never carry one conversation into another chat.
 *
 * @param state the current state.
 * @param id the chat to open.
 * @param projectId the chat's project when the caller knows it (a project screen's note group);
 *     otherwise the project the drawer's listing names is used.
 * @return the next state.
 */
fun reduceChatSelected(
    state: ConversationUiState,
    id: String,
    projectId: String? = null,
): ConversationUiState =
    state.copy(
        selectedChatId = id,
        selectedChatProjectId = projectId ?: state.chats.firstOrNull { it.id == id }?.projectId,
        loadingChatId = id,
        thinkNext = false,
        messages = emptyList(),
        error = null,
        isStreaming = false,
    )

/**
 * Shows the transcript of a chat opened from the drawer, unless the user has since moved on
 * (another chat, New chat, a delete), in which case the late load is dropped.
 *
 * @param state the current state.
 * @param id the chat whose messages loaded.
 * @param messages the chat's messages, oldest first.
 * @return the next state.
 */
fun reduceChatLoaded(
    state: ConversationUiState,
    id: String,
    messages: List<ChatMessage>,
): ConversationUiState = if (state.loadingChatId == id) state.copy(messages = messages, loadingChatId = null) else state

/**
 * A chat opened from the drawer could not be loaded: fall back to an unbound, empty
 * conversation, keeping the draft. A bound chat with no transcript would send the next turn
 * into that chat with none of its context, so it is not kept.
 *
 * @param state the current state.
 * @param id the chat whose load failed.
 * @return the next state.
 */
fun reduceChatLoadFailed(
    state: ConversationUiState,
    id: String,
): ConversationUiState =
    if (state.loadingChatId == id) {
        state.copy(
            selectedChatId = null,
            selectedChatProjectId = null,
            loadingChatId = null,
            messages = emptyList(),
            error = CHAT_LOAD_FAILED,
        )
    } else {
        state
    }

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
            loadingChatId = null,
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

/**
 * Applies a pin, keep, share or move the Mac confirmed to the matching chat. When it is the
 * open chat and it moved, the binding follows it into its new project, so the next turn names
 * the project the chat now lives in.
 *
 * @param state the current state.
 * @param chat the changed chat as the Mac returned it.
 * @return the next state.
 */
fun reduceChatUpdated(
    state: ConversationUiState,
    chat: Chat,
): ConversationUiState {
    val chats = state.chats.map { if (it.id == chat.id) chat else it }
    val projectId = if (state.selectedChatId == chat.id) chat.projectId else state.selectedChatProjectId
    return state.copy(chats = chats, selectedChatProjectId = projectId)
}
