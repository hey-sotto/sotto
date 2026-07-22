// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import android.content.Context
import android.util.Log
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.initializer
import androidx.lifecycle.viewmodel.viewModelFactory
import com.doyledit.sotto.projects.ProjectsClient
import com.doyledit.sotto.projects.StubProjectsClient
import com.doyledit.sotto.session.InMemorySessionStateRepository
import com.doyledit.sotto.session.SessionState
import com.doyledit.sotto.session.SessionStateRepository
import com.doyledit.sotto.transport.LinkStatus
import com.doyledit.sotto.transport.LinkStatusSource
import com.doyledit.sotto.transport.MacPeerStore
import com.doyledit.sotto.transport.SidecarHost
import com.doyledit.sotto.transport.StubLinkStatusSource
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.catch
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch

/**
 * Drives the conversation screen: reduces [ConversationIntent]s into an immutable
 * [ConversationUiState] exposed as a [StateFlow] (the MVI shape from CLAUDE.md).
 *
 * Sending a message appends the user turn plus an empty streaming assistant turn,
 * then collects the [ChatCompletionsClient] flow, folding each [StreamEvent] into the
 * state so tokens render as they arrive. A stream that ends without a
 * [StreamEvent.Done] (a dropped connection, per docs/specs/api.md 9.2) fails the turn.
 *
 * Selecting a project swaps the visible transcript to that project's conversation
 * history, loaded once through [ProjectsClient] and cached so switching between
 * projects is instant and lossless. A load failure surfaces as
 * [ConversationUiState.error] rather than crashing the scope.
 *
 * The link to the Mac is watched through [LinkStatusSource]: each change folds into
 * [ConversationUiState.linkStatus] so the UI can show an offline indicator and block
 * sending until the link returns. A turn that failed on a dropped connection is retried
 * in place with [ConversationIntent.Retry], resending the last user message.
 *
 * The device-local session (the last-open project and its unsent draft) is restored
 * from [SessionStateRepository] the moment the ViewModel is constructed, so a relaunch
 * reopens where the user left off, and every draft edit or project switch is written
 * straight back so the next launch has it.
 *
 * @property client the source of streamed completions.
 * @property projectsClient the source of projects and per-project history.
 * @property linkStatusSource the live status of the iroh link to the Mac.
 * @property sessionStore the device-local store of the last-open project and unsent draft.
 */
class ConversationViewModel(
    private val client: ChatCompletionsClient,
    private val projectsClient: ProjectsClient,
    private val linkStatusSource: LinkStatusSource,
    private val sessionStore: SessionStateRepository,
    private val chatsClient: ChatsClient = StubChatsClient,
) : ViewModel() {
    /**
     * Convenience constructor for callers that do not persist the session: it wires the
     * in-memory session store, which resets each launch (the pre-DataStore build).
     */
    constructor(
        client: ChatCompletionsClient,
        projectsClient: ProjectsClient,
        linkStatusSource: LinkStatusSource,
    ) : this(client, projectsClient, linkStatusSource, InMemorySessionStateRepository())

    /**
     * Convenience constructor for callers that do not inject a transport link source:
     * it wires the canned stub, which reports a single online status.
     */
    constructor(client: ChatCompletionsClient, projectsClient: ProjectsClient) :
        this(client, projectsClient, StubLinkStatusSource)

    /**
     * Convenience constructor for tests and callers that only exercise the streaming
     * conversation: it wires the canned projects stub, which stays dormant until a
     * [ConversationIntent.LoadWorkspace] is dispatched.
     */
    constructor(client: ChatCompletionsClient) : this(client, StubProjectsClient)

    private val _state = MutableStateFlow(restoredState(sessionStore.state.value))
    val state: StateFlow<ConversationUiState> = _state.asStateFlow()

    private var streamJob: Job? = null

    /** The conversation to resend if [ConversationIntent.Retry] fires; null unless the
     * last turn failed on the stream. A load failure leaves this null so retry reloads. */
    private var retryHistory: List<ChatMessage>? = null

    /** The drawer's chat-management collaborator (list, create, delete, rename, select). */
    private val chatManager =
        ChatManager(
            chatsClient = chatsClient,
            state = _state,
            scope = viewModelScope,
            cancelStream = { streamJob?.cancel() },
            onFailure = ::surfaceLoadFailure,
        )

    init {
        viewModelScope.launch {
            linkStatusSource.status().collect { status ->
                _state.update { reduceLinkStatus(it, status) }
            }
        }
        viewModelScope.launch {
            _state
                .map { SessionState(it.selectedProjectId, it.input) }
                .distinctUntilChanged()
                .collect { sessionStore.save(it) }
        }
    }

    fun onIntent(intent: ConversationIntent) {
        when (intent) {
            is ConversationIntent.InputChanged -> _state.update { it.copy(input = intent.text) }
            is ConversationIntent.Send -> send(intent.voice)
            ConversationIntent.Retry -> retry()
            ConversationIntent.LoadWorkspace -> loadWorkspace()
            is ConversationIntent.SelectProject -> selectProject(intent.id)
            is ConversationIntent.SelectChat -> chatManager.select(intent.id)
            ConversationIntent.NewChat -> chatManager.create()
            is ConversationIntent.DeleteChat -> chatManager.delete(intent.id)
            is ConversationIntent.RenameChat -> chatManager.rename(intent.id, intent.title)
        }
    }

    private fun send(voice: Boolean) {
        val current = _state.value
        if (!current.canSend) return
        val history = current.messages + ChatMessage(Role.User, current.input.trim())
        _state.update { it.copy(input = "") }
        startTurn(history, voice)
    }

    private fun retry() {
        if (_state.value.linkStatus == LinkStatus.Offline) return
        val history = retryHistory
        if (history != null) {
            startTurn(history)
            return
        }
        if (_state.value.error != null) loadWorkspace()
    }

    private fun startTurn(
        history: List<ChatMessage>,
        voice: Boolean = false,
    ) {
        retryHistory = null
        _state.update {
            it.copy(
                messages = history + ChatMessage(Role.Assistant, "", isStreaming = true),
                isStreaming = true,
                error = null,
            )
        }
        streamJob?.cancel()
        streamJob = viewModelScope.launch { collectStream(history, voice) }
    }

    private suspend fun collectStream(
        history: List<ChatMessage>,
        voice: Boolean,
    ) {
        var sawDone = false
        var firstToken = true
        val startNs = System.nanoTime()
        Log.i(TIMING_TAG, "turn sent")
        client
            .stream(history, voice)
            .catch { failTurn(history) }
            .collect { event ->
                when (event) {
                    is StreamEvent.Delta -> {
                        if (firstToken) {
                            firstToken = false
                            Log.i(TIMING_TAG, "first token @${(System.nanoTime() - startNs) / 1_000_000}ms")
                        }
                    }
                    is StreamEvent.Done -> {
                        sawDone = true
                        Log.i(TIMING_TAG, "stream done @${(System.nanoTime() - startNs) / 1_000_000}ms")
                    }
                    is StreamEvent.Failed -> retryHistory = history
                    else -> Unit
                }
                _state.update { reduceStreamEvent(it, event) }
            }
        if (!sawDone && _state.value.error == null) failTurn(history)
    }

    private fun failTurn(history: List<ChatMessage>) {
        retryHistory = history
        _state.update { reduceStreamEvent(it, StreamEvent.Failed(CONNECTION_LOST, null)) }
    }

    private fun loadWorkspace() {
        _state.update { it.copy(error = null) }
        viewModelScope.launch {
            runCatching { projectsClient.projects() }
                .onSuccess { projects ->
                    _state.update { reduceProjectsLoaded(it, projects) }
                    ensureHistory(_state.value.selectedProjectId)
                }
                .onFailure { surfaceLoadFailure(it) }
        }
        chatManager.load()
    }

    private fun selectProject(projectId: String?) {
        if (projectId == _state.value.selectedProjectId) return
        streamJob?.cancel()
        retryHistory = null
        _state.update { reduceProjectSelected(it, projectId) }
        ensureHistory(projectId)
    }

    private fun ensureHistory(projectId: String?) {
        if (_state.value.hasHistoryFor(projectId)) return
        viewModelScope.launch {
            runCatching { projectsClient.history(projectId) }
                .onSuccess { messages -> _state.update { reduceHistoryLoaded(it, projectId, messages) } }
                .onFailure { surfaceLoadFailure(it) }
        }
    }

    private fun surfaceLoadFailure(failure: Throwable) {
        if (failure is CancellationException) throw failure
        _state.update { it.copy(error = failure.message ?: LOAD_FAILED) }
    }

    companion object {
        private const val CONNECTION_LOST = "The connection dropped before the reply finished."
        private const val LOAD_FAILED = "Could not reach your Mac to load projects."
        private const val TIMING_TAG = "SottoTiming"

        /**
         * Transitional [ViewModelProvider.Factory] that wires the in-memory stubs so the
         * conversation screen runs before the sidecar-backed transport clients land. It
         * replaces reflective no-arg instantiation of the ViewModel and is the seam a
         * real DI graph will supply once those clients exist, keeping the stub choice
         * out of the ViewModel's constructor surface.
         */
        fun stubFactory(): ViewModelProvider.Factory =
            viewModelFactory {
                initializer {
                    ConversationViewModel(
                        client = StubChatCompletionsClient,
                        projectsClient = StubProjectsClient,
                        linkStatusSource = StubLinkStatusSource,
                        sessionStore = InMemorySessionStateRepository(),
                    )
                }
            }

        /**
         * A [ViewModelProvider.Factory] that streams chat over the real iroh transport:
         * the tunneling client dials the Mac through the in-process sidecar. Projects and
         * link status stay stubbed until their transport-backed clients land.
         *
         * Before pairing there is no Mac to dial (dial trust comes only from pairing,
         * docs/specs/transport.md sections 4 and 5), so a turn fails with a prompt to
         * pair rather than dialing a hardcoded peer. The peer is read per turn, not
         * captured here: this ViewModel lives on the navigation start destination and
         * survives the trip to the pairing screen, so a pairing done mid-session takes
         * effect on the next message rather than the next launch.
         */
        fun transportFactory(context: Context): ViewModelProvider.Factory =
            viewModelFactory {
                initializer {
                    val store = MacPeerStore.forContext(context)
                    val socketPath = SidecarHost.socketPath(context)
                    ConversationViewModel(
                        client = PairingAwareChatCompletionsClient(socketPath, store::load),
                        projectsClient = StubProjectsClient,
                        linkStatusSource = StubLinkStatusSource,
                        sessionStore = InMemorySessionStateRepository(),
                        chatsClient = PairingAwareChatsClient(socketPath, store::load),
                    )
                }
            }
    }
}

/**
 * The initial UI state for a launch, seeded from the persisted [session]: the last-open
 * project and its unsent draft. The transcript stays empty until [ConversationViewModel]
 * loads the workspace, which fetches the restored project's history.
 *
 * @param session the session snapshot read from the store at construction.
 * @return the starting state with the selection and draft restored.
 */
private fun restoredState(session: SessionState): ConversationUiState =
    ConversationUiState(
        selectedProjectId = session.selectedProjectId,
        input = session.draft,
    )
