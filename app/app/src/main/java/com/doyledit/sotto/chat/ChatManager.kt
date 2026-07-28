// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch

/**
 * The drawer's chat-management logic (issue #227), split out of [ConversationViewModel]
 * so the ViewModel stays focused on the streaming turn. It talks to the Mac through
 * [ChatsClient] and folds each result into the shared [state] with the pure reducers in
 * [ChatManagementReducers]; a failure is handed to [onFailure] (the ViewModel's load-error
 * surface) rather than crashing the scope.
 *
 * Arguments:
 *     chatsClient: The transport-backed source of the canonical chat list.
 *     state: The ViewModel's state holder, shared so recents and the transcript stay one
 *         source of truth.
 *     scope: The ViewModel's coroutine scope; every call launches on it.
 *     cancelStream: Tears down any in-flight completion turn (create, delete-of-open, and
 *         select each abandon the current turn).
 *     onFailure: Surfaces a transport failure as a user-visible error.
 */
internal class ChatManager(
    private val chatsClient: ChatsClient,
    private val state: MutableStateFlow<ConversationUiState>,
    private val scope: CoroutineScope,
    private val cancelStream: () -> Unit,
    private val onFailure: (Throwable) -> Unit,
) {
    /** Load the canonical chat list from the Mac so the drawer's recents are real. */
    fun load() {
        scope.launch {
            runCatching { chatsClient.list() }
                .onSuccess { chats -> state.update { reduceChatsLoaded(it, chats) } }
                .onFailure { onFailure(it) }
        }
    }

    /** Create a real, empty chat on the Mac and open it, clearing the transcript at once. */
    fun create() {
        cancelStream()
        state.update { it.copy(messages = emptyList(), input = "", error = null, isStreaming = false) }
        scope.launch {
            runCatching { chatsClient.create() }
                .onSuccess { chat -> state.update { reduceChatCreated(it, chat) } }
                .onFailure { onFailure(it) }
        }
    }

    /** Delete a chat on the Mac; if it was the open chat, fall back to an empty New chat. */
    fun delete(id: String) {
        scope.launch {
            runCatching { chatsClient.delete(id) }
                .onSuccess {
                    if (state.value.selectedChatId == id) cancelStream()
                    state.update { reduceChatDeleted(it, id) }
                }
                .onFailure { onFailure(it) }
        }
    }

    /** Rename a chat on the Mac and reflect the new title in the recents. */
    fun rename(
        id: String,
        title: String,
    ) {
        scope.launch {
            runCatching { chatsClient.rename(id, title) }
                .onSuccess { chat -> state.update { reduceChatRenamed(it, chat) } }
                .onFailure { onFailure(it) }
        }
    }

    /** Open an existing chat, loading its transcript from the Mac. */
    fun select(id: String) {
        if (id == state.value.selectedChatId) return
        cancelStream()
        state.update { it.copy(selectedChatId = id, error = null, isStreaming = false) }
        scope.launch {
            runCatching { chatsClient.messages(id) }
                .onSuccess { messages -> state.update { it.copy(messages = messages) } }
                .onFailure { onFailure(it) }
        }
    }
}
