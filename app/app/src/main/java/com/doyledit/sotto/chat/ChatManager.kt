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
 * [ChatManagementReducers]; a failed list read is handed to [onFailure] (the ViewModel's
 * load-error surface), and a failed change (rename, delete, pin, keep, share, move) to
 * [failures], whose Retry runs that change again, rather than crashing the scope.
 *
 * Arguments:
 *     chatsClient: The transport-backed source of the canonical chat list.
 *     state: The ViewModel's state holder, shared so recents and the transcript stay one
 *         source of truth.
 *     scope: The ViewModel's coroutine scope; every call that reaches the Mac launches on it.
 *     cancelStream: Leaves the current conversation: tears down any in-flight turn and drops
 *         a failed turn's retry. Called only when the open chat actually changes (New chat,
 *         opening a different chat, deleting the open chat).
 *     onFailure: Surfaces a failed list read as a user-visible error.
 *     failures: Records a failed change, with its own message and Retry.
 */
internal class ChatManager(
    private val chatsClient: ChatsClient,
    private val state: MutableStateFlow<ConversationUiState>,
    private val scope: CoroutineScope,
    private val cancelStream: () -> Unit,
    private val onFailure: (Throwable) -> Unit,
    val failures: ChatActionFailures = ChatActionFailures(state),
) {
    // Every list read and every confirmed change goes through one ordering, so a stale read
    // never lands over a newer read or over a change applied after it began.
    private val reads = OrderedListReads()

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
    fun refresh() {
        scope.launch { readChatsQuietly() }
    }

    /**
     * Read the list (hidden voice chats included, so the drawer can count them) and apply it
     * unless something newer already landed.
     */
    private suspend fun readChats() {
        reads.read({ chatsClient.list(HiddenFilter.ANY) }) { chats -> state.update { reduceChatsLoaded(it, chats) } }
    }

    @Suppress("TooGenericExceptionCaught")
    private suspend fun readChatsQuietly() {
        try {
            readChats()
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (ignored: Exception) {
            // Best-effort: the next load or turn reads the list again.
        }
    }

    /** Apply a change the Mac confirmed, invalidating reads in flight. */
    private fun applyChange(reduce: (ConversationUiState) -> ConversationUiState) {
        reads.change { state.update(reduce) }
    }

    /**
     * Start a new conversation bound to no chat. Nothing is created on the Mac: the first
     * send creates the chat and the Mac titles it (issue #444), so New chat leaves no empty
     * row in the drawer. With a [projectId], the first send names that project, so the chat is
     * created inside it.
     */
    fun startNew(projectId: String? = null) {
        cancelStream()
        state.update { reduceNewChat(it, projectId) }
    }

    /** Delete a chat on the Mac; if it was the open chat, fall back to an unbound New chat. */
    fun delete(id: String) {
        scope.launch {
            runCatching { chatsClient.delete(id) }
                .onSuccess {
                    if (state.value.selectedChatId == id) cancelStream()
                    applyChange { reduceChatDeleted(it, id) }
                    failures.succeeded(ChatChange.DELETE, id)
                }
                .onFailure { failures.failed(it, ChatChange.DELETE, id, again = { delete(id) }) }
        }
    }

    /** Rename a chat on the Mac and reflect the new title in the recents. */
    fun rename(
        id: String,
        title: String,
    ) {
        scope.launch {
            runCatching { chatsClient.rename(id, title) }
                .onSuccess { chat ->
                    applyChange { reduceChatRenamed(it, chat) }
                    failures.succeeded(ChatChange.RENAME, id)
                }
                .onFailure { failures.failed(it, ChatChange.RENAME, id, again = { rename(id, title) }) }
        }
    }

    /**
     * Change a chat's pin, keep, share or project on the Mac (one PATCH carrying only the given
     * fields), apply the chat the Mac returned, and then re-read the list, since a change can
     * move other state the phone does not model (a move makes a shared chat private).
     *
     * Arguments:
     *     change: Which change this is, for its failure message and Retry.
     *     id: The chat to change.
     *     pinned: Pin or unpin it.
     *     hidden: Only `false`: keep a hidden voice chat in the list.
     *     shared: Make it shared or private.
     *     projectId: The project to move it into; always a real project id.
     */
    @Suppress("LongParameterList") // one optional field per PATCH key, plus what the change is
    fun update(
        change: ChatChange,
        id: String,
        pinned: Boolean? = null,
        hidden: Boolean? = null,
        shared: Boolean? = null,
        projectId: String? = null,
    ) {
        scope.launch {
            runCatching {
                chatsClient.update(id, pinned = pinned, hidden = hidden, shared = shared, projectId = projectId)
            }
                .onSuccess { chat ->
                    applyChange { reduceChatUpdated(it, chat) }
                    failures.succeeded(change, id)
                    readChatsQuietly()
                }
                .onFailure { failure ->
                    val again = { update(change, id, pinned, hidden, shared, projectId) }
                    failures.failed(failure, change, id, again)
                }
        }
    }

    /**
     * Open an existing chat, loading its transcript from the Mac, and bind the conversation
     * to it so the next send appends to that chat (issue #444). Sending waits for the load,
     * and a failed load leaves an unbound conversation with an error. The Mac is also asked
     * to warm the chat's prompt, fire and forget, so the first turn starts fast. A known
     * [projectId] binds the chat under it; otherwise the listing's project is used.
     */
    fun select(
        id: String,
        projectId: String? = null,
    ) {
        if (id == state.value.selectedChatId) return
        cancelStream()
        state.update { reduceChatSelected(it, id, projectId) }
        // warm() never throws by contract (the catch is a second line of defence); it runs on
        // its own so a slow warm never holds up the transcript load.
        scope.launch { runCatching { chatsClient.warm(id) } }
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
}
