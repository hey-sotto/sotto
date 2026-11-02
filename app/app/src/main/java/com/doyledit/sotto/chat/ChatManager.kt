// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull

/** How long a chat opened from the drawer may take to load before it counts as failed. */
internal const val CHAT_LOAD_TIMEOUT_MS: Long = 15_000L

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
 *     scope: The ViewModel's coroutine scope; every call that reaches the Mac launches on it.
 *     cancelStream: Leaves the current conversation: tears down any in-flight turn and drops
 *         a failed turn's retry. Called only when the open chat actually changes (New chat,
 *         opening a different chat, deleting the open chat).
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
    // served it, so it must not land over a newer read, or over a rename or delete that
    // this manager applied after the read began (that would bring a deleted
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

    /** Apply a rename or delete the Mac confirmed, invalidating reads in flight. */
    private fun applyChange(reduce: (ConversationUiState) -> ConversationUiState) {
        changesApplied++
        state.update(reduce)
    }

    /**
     * Start a new conversation bound to no chat. Nothing is created on the Mac: the first
     * send creates the chat and the Mac titles it (issue #444), so New chat leaves no empty
     * row in the drawer.
     */
    fun startNew() {
        cancelStream()
        state.update(::reduceNewChat)
    }

    /** Delete a chat on the Mac; if it was the open chat, fall back to an unbound New chat. */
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

    /**
     * Open an existing chat, loading its transcript from the Mac, and bind the conversation
     * to it so the next send appends to that chat (issue #444). Sending waits for the load,
     * and a failed load leaves an unbound conversation with an error.
     */
    fun select(id: String) {
        if (id == state.value.selectedChatId) return
        cancelStream()
        state.update { reduceChatSelected(it, id) }
        scope.launch {
            // Each outcome applies only while this chat is still the one loading: a slow load
            // for a chat the user has since left (another chat, a New chat) must not touch the
            // conversation now on screen.
            // A load past its deadline fails like any other: a hung one would block sending, and
            // keep voice mode's mic closed, for good. withTimeoutOrNull rather than withTimeout,
            // since the latter's expiry is a CancellationException and would be rethrown.
            runCatching { withTimeoutOrNull(CHAT_LOAD_TIMEOUT_MS) { chatsClient.messages(id) } }
                .onSuccess { messages ->
                    state.update {
                        if (messages == null) reduceChatLoadFailed(it, id) else reduceChatLoaded(it, id, messages)
                    }
                }
                .onFailure { failure ->
                    if (failure is CancellationException) throw failure
                    state.update { reduceChatLoadFailed(it, id) }
                }
        }
    }

    private companion object {
        /** How many times a read overtaken by a local change is retried before giving up. */
        const val MAX_LIST_READS = 3
    }
}
