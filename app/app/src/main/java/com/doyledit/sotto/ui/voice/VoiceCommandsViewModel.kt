// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.voice

import android.content.Context
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.initializer
import androidx.lifecycle.viewmodel.viewModelFactory
import com.doyledit.sotto.chat.Chat
import com.doyledit.sotto.chat.ChatMessage
import com.doyledit.sotto.chat.ChatsClient
import com.doyledit.sotto.chat.HiddenFilter
import com.doyledit.sotto.chat.OrderedListReads
import com.doyledit.sotto.chat.PairingAwareChatsClient
import com.doyledit.sotto.diagnostics.LinkEventCollapser
import com.doyledit.sotto.transport.MacPeerStore
import com.doyledit.sotto.transport.SidecarHost
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch

/**
 * The Voice commands screen's state.
 *
 * @property chats the hidden voice chats, newest activity first.
 * @property loading true until the first read lands.
 * @property error a human-readable failure, cleared by the next successful action.
 * @property loadFailed true when the last read of the list failed, so the screen offers Retry.
 * @property openChat the voice command being read, or null on the list.
 * @property transcript the open voice command's messages, oldest first.
 * @property transcriptLoading true while the open voice command's messages load.
 * @property transcriptError why the open voice command's messages could not be loaded, shown in
 *     place of its transcript; Close returns to the list.
 */
data class VoiceCommandsUiState(
    val chats: List<Chat> = emptyList(),
    val loading: Boolean = true,
    val error: String? = null,
    val loadFailed: Boolean = false,
    val openChat: Chat? = null,
    val transcript: List<ChatMessage> = emptyList(),
    val transcriptLoading: Boolean = false,
    val transcriptError: String? = null,
)

/** What the Voice commands screen asks of its ViewModel. */
sealed interface VoiceCommandsIntent {
    /** Read the hidden voice chats from the Mac (on show, and from Retry after a failed read). */
    data object Load : VoiceCommandsIntent

    /** Keep a voice command: it moves into the drawer's list for good. */
    data class Keep(val id: String) : VoiceCommandsIntent

    /** Pin a voice command, which also keeps it, so it shows under Pinned. */
    data class Pin(val id: String) : VoiceCommandsIntent

    /** Delete a voice command on the Mac. */
    data class Delete(val id: String) : VoiceCommandsIntent

    /** Open a voice command to read it. Reading never promotes it. */
    data class Open(val id: String) : VoiceCommandsIntent

    /** Close the open voice command and return to the list. */
    data object Close : VoiceCommandsIntent
}

/**
 * Drives the Voice commands screen: the chats the "Hey Sotto" overlay started, which stay out
 * of the drawer's list until promoted. It lists them newest first and offers Keep, Pin, and
 * Delete, each one change on the Mac followed by a fresh read. Opening one shows its
 * transcript read-only: it sends no PATCH and no turn, so reading a voice command never
 * promotes it (promotion is an explicit server-side change).
 *
 * @property chatsClient the transport-backed chat surface on the Mac.
 */
class VoiceCommandsViewModel(
    private val chatsClient: ChatsClient,
) : ViewModel() {
    private val _state = MutableStateFlow(VoiceCommandsUiState())
    val state: StateFlow<VoiceCommandsUiState> = _state.asStateFlow()

    private val reads = OrderedListReads()

    fun onIntent(intent: VoiceCommandsIntent) {
        when (intent) {
            VoiceCommandsIntent.Load -> {
                _state.update { it.copy(loading = it.chats.isEmpty(), loadFailed = false, error = null) }
                launchCatching(loadFailed = true) { read() }
            }
            is VoiceCommandsIntent.Keep -> change(intent.id) { chatsClient.update(intent.id, hidden = false) }
            // Pinned lists only chats that are not hidden, so a pin keeps the chat too.
            is VoiceCommandsIntent.Pin ->
                change(intent.id) { chatsClient.update(intent.id, pinned = true, hidden = false) }
            is VoiceCommandsIntent.Delete -> change(intent.id) { chatsClient.delete(intent.id) }
            is VoiceCommandsIntent.Open -> open(intent.id)
            VoiceCommandsIntent.Close ->
                _state.update {
                    it.copy(
                        openChat = null,
                        transcript = emptyList(),
                        transcriptLoading = false,
                        transcriptError = null,
                    )
                }
        }
    }

    private suspend fun read() {
        reads.read({ chatsClient.list(HiddenFilter.ONLY) }) { chats ->
            val hidden = chats.filter { it.hidden }.sortedByDescending { it.lastActivityAt }
            _state.update { it.copy(chats = hidden, loading = false, error = null, loadFailed = false) }
        }
    }

    /** Make one change on the Mac, drop the chat from this list, then read the list again. */
    private fun change(
        id: String,
        call: suspend () -> Unit,
    ) {
        launchCatching {
            call()
            reads.change {
                _state.update { state ->
                    val closing = state.openChat?.id == id
                    state.copy(
                        chats = state.chats.filterNot { it.id == id },
                        error = null,
                        openChat = if (closing) null else state.openChat,
                        transcript = if (closing) emptyList() else state.transcript,
                    )
                }
            }
            read()
        }
    }

    private fun open(id: String) {
        val chat = _state.value.chats.firstOrNull { it.id == id } ?: return
        _state.update {
            it.copy(openChat = chat, transcript = emptyList(), transcriptLoading = true, transcriptError = null)
        }
        viewModelScope.launch {
            val result = runCatching { chatsClient.messages(id) }
            result.exceptionOrNull()?.let { if (it is CancellationException) throw it }
            // A load for a voice command the owner has since left must not replace another.
            _state.update { state ->
                if (state.openChat?.id != id) {
                    state
                } else {
                    state.copy(
                        transcript = result.getOrDefault(emptyList()),
                        transcriptLoading = false,
                        transcriptError = result.exceptionOrNull()?.let { it.message ?: TRANSCRIPT_FAILED },
                    )
                }
            }
        }
    }

    /** Run [block], showing its failure; a failed read ([loadFailed]) also offers Retry. */
    private fun launchCatching(
        loadFailed: Boolean = false,
        block: suspend () -> Unit,
    ) {
        viewModelScope.launch {
            runCatching { block() }.onFailure { failure ->
                if (failure is CancellationException) throw failure
                _state.update {
                    it.copy(
                        loading = false,
                        transcriptLoading = false,
                        error = failure.message ?: LOAD_FAILED,
                        loadFailed = loadFailed,
                    )
                }
            }
        }
    }

    companion object {
        private const val LOAD_FAILED = "Could not reach your Mac."
        private const val TRANSCRIPT_FAILED = "Could not load this voice command."

        /** A factory that reaches the paired Mac over the in-process sidecar. */
        fun factory(context: Context): ViewModelProvider.Factory =
            viewModelFactory {
                initializer {
                    val store = MacPeerStore.forContext(context)
                    VoiceCommandsViewModel(
                        PairingAwareChatsClient(
                            SidecarHost.socketPath(context),
                            store::load,
                            LinkEventCollapser.dataPlane(context),
                        ),
                    )
                }
            }
    }
}
