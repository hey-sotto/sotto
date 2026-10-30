// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import kotlinx.coroutines.CancellationException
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
    // Ordering for list reads. A read answers with the list as it was when the Mac
    // served it, so it must not land over a newer read, or over a create, rename, or
    // delete that this manager applied after the read began (that would bring a deleted
    // chat back or revert a rename). Every access runs on the scope's main dispatcher.
    private var readsStarted = 0
    private var newestReadApplied = 0
    private var changesApplied = 0

    /** Load the canonical chat list from the Mac so the drawer's recents are real. */
    fun load() {
        scope.launch {
            runCatching { readChats() }
                .onFailure { onFailure(it) }
        }
    }

    /**
     * Re-read the chat list after a turn the Mac answered, so the drawer shows the chat the
     * turn created and the title the Mac gave it (#396). Unlike [load], a failure here is
     * dropped: the turn already worked, and the drawer keeps the list it had.
     */
    @Suppress("TooGenericExceptionCaught")
    fun refresh() {
        scope.launch {
            try {
                readChats()
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (ignored: Exception) {
                // Best-effort: the next load or turn reads the list again.
            }
        }
    }

    /**
     * Read the list and apply it unless something newer already landed. A read that a
     * newer read overtook is dropped; one that a local change overtook is read again, up
     * to [MAX_LIST_READS] times, since the change is already on the Mac.
     */
    private suspend fun readChats() {
        repeat(MAX_LIST_READS) {
            val read = ++readsStarted
            val changesBefore = changesApplied
            val chats = chatsClient.list()
            if (read < newestReadApplied) return
            if (changesApplied == changesBefore) {
                newestReadApplied = read
                state.update { reduceChatsLoaded(it, chats) }
                return
            }
        }
    }

    /** Apply a create, rename, or delete the Mac confirmed, invalidating reads in flight. */
    private fun applyChange(reduce: (ConversationUiState) -> ConversationUiState) {
        changesApplied++
        state.update(reduce)
    }

    /** Create a real, empty chat on the Mac and open it, clearing the transcript at once. */
    fun create() {
        cancelStream()
        val priorSelection = state.value.selectedChatId
        state.update { it.copy(messages = emptyList(), input = "", error = null, isStreaming = false) }
        scope.launch {
            runCatching { chatsClient.create() }
                // The create round-trip is async: if the user opened a specific chat while
                // it was in flight, adopt the new chat into the recents but do not yank the
                // selection or transcript away from where they navigated. Only open it when
                // the selection is still where create() left it.
                .onSuccess { chat ->
                    applyChange {
                        if (it.selectedChatId == priorSelection) {
                            reduceChatCreated(it, chat)
                        } else {
                            reduceChatRecorded(it, chat)
                        }
                    }
                }
                .onFailure { onFailure(it) }
        }
    }

    /** Delete a chat on the Mac; if it was the open chat, fall back to an empty New chat. */
    fun delete(id: String) {
        scope.launch {
            runCatching { chatsClient.delete(id) }
                .onSuccess {
                    if (state.value.selectedChatId == id) cancelStream()
                    applyChange { reduceChatDeleted(it, id) }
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
                .onSuccess { chat -> applyChange { reduceChatRenamed(it, chat) } }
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
                // Only apply the transcript while its chat is still selected: a slow load
                // for a chat the user has since switched away from (or a fresh New chat)
                // must not clobber the visible transcript. This mirrors reduceHistoryLoaded
                // on the project path.
                .onSuccess { messages ->
                    state.update { if (it.selectedChatId == id) it.copy(messages = messages) else it }
                }
                .onFailure { onFailure(it) }
        }
    }

    private companion object {
        /** How many times a read overtaken by a local change is retried before giving up. */
        const val MAX_LIST_READS = 3
    }
}
