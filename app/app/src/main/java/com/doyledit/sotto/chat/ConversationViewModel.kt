// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import android.content.Context
import android.os.SystemClock
import android.util.Log
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.initializer
import androidx.lifecycle.viewmodel.viewModelFactory
import com.doyledit.sotto.diagnostics.AndroidDeviceContextSource
import com.doyledit.sotto.diagnostics.DiagnosticsLog
import com.doyledit.sotto.diagnostics.LinkEventCollapser
import com.doyledit.sotto.diagnostics.LinkFailure
import com.doyledit.sotto.diagnostics.LinkFailureMapper
import com.doyledit.sotto.diagnostics.ServedBy
import com.doyledit.sotto.diagnostics.TurnMode
import com.doyledit.sotto.diagnostics.TurnStage
import com.doyledit.sotto.diagnostics.TurnTimer
import com.doyledit.sotto.fastpath.FastPathAssets
import com.doyledit.sotto.fastpath.FastPathCoordinator
import com.doyledit.sotto.fastpath.FastPathReply
import com.doyledit.sotto.fastpath.FastPathScene
import com.doyledit.sotto.llm.MediaPipeOnDeviceLlm
import com.doyledit.sotto.models.ServedModelSink
import com.doyledit.sotto.models.ServedModels
import com.doyledit.sotto.notify.Alerts
import com.doyledit.sotto.outbox.LocalTurnEcho
import com.doyledit.sotto.outbox.LocalTurnOutbox
import com.doyledit.sotto.outbox.LocalTurnOutboxes
import com.doyledit.sotto.outbox.LocalTurns
import com.doyledit.sotto.projects.PairingAwareProjectsRestClient
import com.doyledit.sotto.projects.ProjectsClient
import com.doyledit.sotto.projects.ProjectsRestClient
import com.doyledit.sotto.projects.StubProjectsRestClient
import com.doyledit.sotto.session.InMemorySessionStateRepository
import com.doyledit.sotto.session.SessionState
import com.doyledit.sotto.session.SessionStateRepository
import com.doyledit.sotto.storekey.KeyRotation
import com.doyledit.sotto.storekey.StoreKeyDelivery
import com.doyledit.sotto.sync.SyncGraph
import com.doyledit.sotto.transport.LinkStatus
import com.doyledit.sotto.transport.LinkStatusSource
import com.doyledit.sotto.transport.LocalSocketConnector
import com.doyledit.sotto.transport.MacPeerStore
import com.doyledit.sotto.transport.ProbingLinkStatusSource
import com.doyledit.sotto.transport.SidecarHost
import com.doyledit.sotto.transport.StubLinkStatusSource
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.catch
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.util.UUID

/**
 * Drives the conversation screen: reduces [ConversationIntent]s into an immutable
 * [ConversationUiState] exposed as a [StateFlow] (the MVI shape from CLAUDE.md).
 *
 * Sending a message appends the user turn plus an empty streaming assistant turn,
 * then collects the [ChatCompletionsClient] flow, folding each [StreamEvent] into the
 * state so tokens render as they arrive. A stream that ends without a
 * [StreamEvent.Done] (a dropped connection, per docs/specs/api.md 9.2) fails the turn.
 *
 * A conversation stays in one chat on the Mac (issue #444): every turn carries the
 * conversation's [ConversationUiState.binding], and an unbound conversation adopts the chat
 * the Mac echoes on its first turn ([StreamEvent.Routed]). Each ViewModel is one
 * conversation's owner, so the wake-word overlay, which builds its own per session, gets a
 * new chat per wake that its follow-ups share.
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
 * The conversation also feeds the link source: a turn the transport could not deliver, and
 * a turn the phone answered by itself, both ask it to re-check now
 * ([LinkStatusSource.recheck]), and [ConversationIntent.Reconnect] does the same from the
 * offline banner. That is what turns a Mac that went to sleep mid-session into a real
 * offline banner instead of a bare error over a link the UI still calls online (#291).
 *
 * The device-local session (the last-open project and its unsent draft) is restored
 * from [SessionStateRepository] the moment the ViewModel is constructed, so a relaunch
 * reopens where the user left off, and every draft edit or project switch is written
 * straight back so the next launch has it.
 *
 * When the phone carries an installed edge model, an offline link no longer blocks a turn:
 * [edgeReady] is folded into the state at construction, on every link change, and on every
 * workspace load, and [client] reroutes the turn to the on-device model (issue #290).
 * Readiness is re-read rather than snapshotted once, so a bundle installed while the app is
 * alive is noticed the next time the screen loads or the link moves.
 *
 * @property client the source of streamed completions.
 * @property projectsClient the source of projects and per-project history.
 * @property linkStatusSource the live status of the iroh link to the Mac.
 * @property sessionStore the device-local store of the last-open project and unsent draft.
 * @property edgeReady whether the phone's own model can answer a turn without the Mac.
 * @property servedModels receives the model each Mac reply names ([StreamEvent.ServedBy]),
 *     which keeps the model badge on the model that actually answered.
 * @property fastPath tries a spoken final transcript against the phone's strict matcher before the
 *     client is called; a match is answered on the phone and the turn never reaches [client].
 * @property outbox queues each exchange the phone answered itself and reports it to the Mac, under
 *     this conversation's key (a new chat, another chat or a deleted open chat starts a new key).
 * @property origin the surface the conversation runs on; the wake overlay's records send
 *     `X-Sotto-Origin: wake`.
 * @property projectsRestClient the Mac's own project listing, which marks the default project:
 *     the drawer groups chats under it and a move to "No project" names the default's id.
 */
@Suppress("LongParameterList", "TooManyFunctions") // seam-injection point; the turn plumbing is one cohesive loop
class ConversationViewModel(
    private val client: ChatCompletionsClient,
    private val projectsClient: ProjectsClient,
    private val linkStatusSource: LinkStatusSource,
    private val sessionStore: SessionStateRepository,
    private val chatsClient: ChatsClient = StubChatsClient,
    private val edgeReady: () -> Boolean = { false },
    private val onLinkOnline: suspend () -> Unit = {},
    private val servedModels: ServedModelSink = ServedModels,
    private val projectsRestClient: ProjectsRestClient = StubProjectsRestClient,
    /** The phone's quick commands (timers, flashlight, media, battery, the time); null leaves every turn to the Mac. */
    private val fastPath: FastPathCoordinator? = null,
    /** Reports phone-handled exchanges to the Mac; null (a preview, a test) reports nothing. */
    private val outbox: LocalTurnOutbox? = null,
    /** Which surface this conversation is: the wake overlay's records say so, so their chat starts hidden. */
    private val origin: ChatOrigin = ChatOrigin.APP,
    /** Times each turn for the diagnostics log; the voice loop marks its own stages on it. */
    val turnTimer: TurnTimer = TurnTimer(DiagnosticsLog.None, System::currentTimeMillis, SystemClock::elapsedRealtime),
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

    private val _state = MutableStateFlow(restoredState(sessionStore.state.value))
    val state: StateFlow<ConversationUiState> = _state.asStateFlow()

    private var streamJob: Job? = null

    /** What answered the turn in flight, for its timing record. */
    private var turnServedBy = ServedBy.MAC

    /** The conversation to resend if [ConversationIntent.Retry] fires; null unless the
     * last turn failed on the stream. A load failure leaves this null so retry reloads. */
    private var retryHistory: List<ChatMessage>? = null

    /**
     * The turn id and voice flag the turn in flight went out with. Retry resends both, so the
     * Mac sees the same turn (issue #445) and stores the user message once.
     */
    private var sentTurnId: String? = null
    private var sentTurnVoice = false
    private var sentTurnThink = false

    /** Names this conversation to the outbox; replaced whenever the open chat changes. */
    private var conversationKey: String? = outbox?.newKey()

    /** The drawer's chat-management collaborator (list, create, delete, rename, select). */
    private val chatManager =
        ChatManager(
            chatsClient = chatsClient,
            state = _state,
            scope = viewModelScope,
            // Called only when the open chat actually changes. Leaving a conversation drops its
            // failed turn's retry, so a later Retry can never resend one conversation's
            // transcript into another; tapping the open chat or deleting another keeps it.
            cancelStream = {
                abandonTurn()
                streamJob?.cancel()
                retryHistory = null
                conversationKey = outbox?.newKey()
            },
            onFailure = ::surfaceLoadFailure,
        )

    /** Pin, keep, move and share, plus the projects the drawer groups chats under. */
    private val chatOrganizer = ChatOrganizer(projectsRestClient, chatManager, _state, viewModelScope)

    init {
        _state.update { it.copy(edgeFallbackReady = edgeReady()) }
        viewModelScope.launch {
            var previous: LinkStatus? = null
            linkStatusSource.status().collect { status ->
                // Re-read edge readiness here rather than only at construction: the bundle
                // can be installed while this ViewModel is alive, and a link change is
                // exactly when the answer starts to matter. Workspace loads refresh it too,
                // since a steady link emits once and then stays quiet.
                _state.update { reduceLinkStatus(it, status).copy(edgeFallbackReady = edgeReady()) }
                // On the transition into Online, give the store-key deliverer a chance to
                // unlock a Mac that came up locked (issue #363). It is a no-op unless the Mac
                // actually reports locked, so it never bumps the sync epoch needlessly.
                if (status == LinkStatus.Online && previous != LinkStatus.Online) {
                    // Launch rather than await: a slow unlock dial must not block the status
                    // collector (and with it the offline banner and send-gating). The unlock is
                    // best-effort (the turn decorator also recovers a locked Mac) and
                    // ensureUnlocked() swallows its own faults, so a fire-and-forget is safe.
                    viewModelScope.launch { onLinkOnline() }
                    outbox?.flush()
                }
                previous = status
            }
        }
        outbox?.let { queue -> viewModelScope.launch { queue.echoes.collect(::adoptEcho) } }
        viewModelScope.launch {
            _state
                .map { SessionState(it.selectedProjectId, it.input) }
                .distinctUntilChanged()
                .collect { sessionStore.save(it) }
        }
    }

    fun onIntent(intent: ConversationIntent) {
        when (intent) {
            is ConversationIntent.InputChanged, ConversationIntent.ToggleThink -> editDraft(intent)
            is ConversationIntent.Send -> send(intent.voice, intent.turnId, intent.rawTranscript)
            ConversationIntent.Retry -> retry()
            ConversationIntent.Reconnect -> linkStatusSource.recheck()
            ConversationIntent.LoadWorkspace -> loadWorkspace()
            is ConversationIntent.SelectProject -> selectProject(intent.id)
            is ConversationIntent.SelectChat -> chatManager.select(intent.id, intent.projectId)
            ConversationIntent.NewChat -> chatManager.startNew()
            is ConversationIntent.DeleteChat -> chatManager.delete(intent.id)
            is ConversationIntent.RenameChat -> chatManager.rename(intent.id, intent.title)
            is ConversationIntent.Organize -> chatOrganizer.onIntent(intent)
            ConversationIntent.DrawerOpened -> chatOrganizer.refreshLists()
            is ConversationIntent.ProjectChange -> chatOrganizer.onProjectChange(intent)
        }
    }

    /** The composer's own controls: the draft text and the "Think harder" toggle. */
    private fun editDraft(intent: ConversationIntent) {
        when (intent) {
            is ConversationIntent.InputChanged -> _state.update { it.copy(input = intent.text) }
            ConversationIntent.ToggleThink -> _state.update(::reduceToggleThink)
            else -> Unit
        }
    }

    private fun send(
        voice: Boolean,
        turnId: String?,
        rawTranscript: String?,
    ) {
        // Only a spoken turn carries its raw transcript, and the fast path runs before the
        // offline gate: a timer needs neither the Mac nor a phone model.
        if (fastPath != null && isSpokenCandidate(voice, rawTranscript)) {
            viewModelScope.launch {
                if (!sendFastPath(fastPath, rawTranscript.orEmpty(), turnId)) sendToMac(voice, turnId)
            }
            return
        }
        sendToMac(voice, turnId)
    }

    /**
     * Whether the fast path would take [rawTranscript] right now, without running anything or
     * writing the log. The voice loop asks this before it refuses a send for being offline.
     */
    suspend fun fastPathApplies(rawTranscript: String?): Boolean =
        fastPath != null &&
            !rawTranscript.isNullOrBlank() &&
            fastPath.plan(rawTranscript, fastPathScene(_state.value), record = false) != null

    private fun isSpokenCandidate(
        voice: Boolean,
        rawTranscript: String?,
    ): Boolean = voice && !rawTranscript.isNullOrBlank() && _state.value.input.isNotBlank()

    /** Which chat the transcript on screen belongs to: changes on a chat or project switch. */
    private fun chatKey(s: ConversationUiState) = Triple(s.selectedProjectId, s.selectedChatId, s.binding)

    private fun fastPathScene(state: ConversationUiState) =
        FastPathScene(
            streaming = state.isStreaming,
            loadingChat = state.loadingChatId != null,
            projectId = state.binding?.projectId,
            defaultProjectId = state.drawerProjects.firstOrNull { it.isDefault }?.id,
        )

    /** Answers a matched request on the phone; false (nothing run) hands the turn to the Mac. */
    private suspend fun sendFastPath(
        coordinator: FastPathCoordinator,
        rawTranscript: String,
        turnId: String?,
    ): Boolean {
        val shown = _state.value.input.trim()
        val binding = _state.value.binding
        val key = conversationKey
        // When it was said, not when the action finished or the report was queued.
        val saidAt = System.currentTimeMillis()
        val serial = turnTimer.serial
        val chat = chatKey(_state.value)
        val plan = coordinator.plan(rawTranscript, fastPathScene(_state.value)) ?: return false
        val reply = coordinator.run(plan)
        retryHistory = null
        // The action is done either way; the exchange belongs to the chat it was said in, so a
        // switch while it ran leaves the transcript now on screen alone.
        _state.update {
            if (chatKey(it) != chat) {
                it.copy(turnsStarted = it.turnsStarted + 1)
            } else {
                it.copy(
                    messages =
                        it.messages +
                            ChatMessage(Role.User, shown) +
                            ChatMessage(
                                Role.Assistant,
                                reply.text,
                                silent = !reply.speak,
                                activity = listOf(ActivityItem.served(ActivityItem.LOCAL_SERVED_LABEL)),
                            ),
                    input = "",
                    isStreaming = false,
                    error = null,
                    turnsStarted = it.turnsStarted + 1,
                )
            }
        }
        turnTimer.markFor(serial, TurnStage.FIRST_BYTE)
        val failure = if (reply.ok) null else LinkFailure.OTHER
        turnTimer.finishFor(serial, ServedBy.ON_DEVICE, ok = reply.ok, failure = failure)
        // After the reply is on screen: queueing touches the disk and the Keystore, and the report
        // is sent after the reply is spoken, never before.
        reportToMac(key, binding, turnId, shown, reply, saidAt)
        return true
    }

    // The exchange happened whatever the owner did meanwhile, so it is queued under the conversation
    // it was said in and survives this ViewModel being cleared (the wake overlay ending).
    @Suppress("TooGenericExceptionCaught") // any storage or Keystore fault is contained here
    private suspend fun reportToMac(
        key: String?,
        binding: ChatBinding?,
        turnId: String?,
        shown: String,
        reply: FastPathReply,
        saidAt: Long,
    ) {
        val queue = outbox ?: return
        try {
            withContext(NonCancellable) {
                val wake = origin == ChatOrigin.WAKE
                val turn =
                    LocalTurns.forExchange(
                        key ?: queue.newKey(),
                        binding,
                        wake,
                        turnId,
                        shown,
                        reply,
                        saidAt,
                    )
                queue.enqueue(turn)
            }
            queue.flush()
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (
            @Suppress("SwallowedException") fault: Exception,
        ) {
            // Storage full or a Keystore fault: the reply is already shown, so the exchange is lost
            // quietly. The log names no text.
            Log.w(TAG, "outbox: could not queue an exchange")
        }
    }

    private fun sendToMac(
        voice: Boolean,
        turnId: String?,
    ) {
        val current = _state.value
        if (!current.canSend) return
        val history = current.messages + ChatMessage(Role.User, current.input.trim())
        // The toggle covers this one typed send and resets either way; a spoken turn never thinks.
        val think = current.thinkNext && current.canThink && !voice
        _state.update { it.copy(input = "", thinkNext = false) }
        // Every send names its turn; the voice loop's own id is kept, a typed one is minted.
        startTurn(history, voice, turnId ?: UUID.randomUUID().toString(), think = think)
    }

    private fun retry() {
        val current = _state.value
        if (current.linkStatus == LinkStatus.Offline && !current.edgeFallbackReady) return
        val history = retryHistory
        if (history != null) {
            startTurn(history, sentTurnVoice, sentTurnId, beginTimer = true, think = sentTurnThink)
            return
        }
        if (_state.value.error != null) loadWorkspace()
    }

    private fun startTurn(
        history: List<ChatMessage>,
        voice: Boolean,
        turnId: String?,
        beginTimer: Boolean = !voice,
        think: Boolean = false,
    ) {
        retryHistory = null
        sentTurnThink = think
        sentTurnId = turnId
        sentTurnVoice = voice
        // A voice turn was begun by the voice loop when the owner invoked it; typed sends and
        // retries begin here.
        if (beginTimer) turnTimer.begin(TurnMode.TYPED)
        turnServedBy = ServedBy.MAC
        _state.update {
            it.copy(
                messages = history + ChatMessage(Role.Assistant, "", isStreaming = true),
                isStreaming = true,
                error = null,
                turnsStarted = it.turnsStarted + 1,
            )
        }
        streamJob?.cancel()
        // The turn goes to the chat this conversation is bound to (issue #444), read when the
        // turn starts; the Mac's echo of a new chat binds it through reduceStreamEvent.
        val binding = _state.value.binding
        val serial = turnTimer.serial
        val key = conversationKey
        streamJob = viewModelScope.launch { collectStream(history, voice, turnId, binding, serial, key, think) }
    }

    private suspend fun collectStream(
        history: List<ChatMessage>,
        voice: Boolean,
        turnId: String?,
        binding: ChatBinding?,
        serial: Long,
        key: String?,
        think: Boolean,
    ) {
        val progress = TurnProgress(startedBound = binding?.chatId != null)
        // Only a typed send with the toggle on asks for thinking; a voice send never does.
        client
            .stream(history, voice, turnId, binding, think = think)
            .catch { failTurn(history, serial) }
            .collect { event ->
                progress.observe(event)
                bindOutbox(key, event)
                when (event) {
                    is StreamEvent.Failed -> {
                        // A gone chat is not retried: the message went back to the composer,
                        // and resending the old transcript would carry it into a new chat.
                        retryHistory = history.takeUnless { event.code == TunnelingChatCompletionsClient.CHAT_GONE }
                        // Only a transport failure says anything about the link. A refusal
                        // the Mac itself sent proves the opposite: it answered.
                        if (event.code == TunnelingChatCompletionsClient.MAC_UNREACHABLE) {
                            linkStatusSource.recheck()
                        }
                        val failure = LinkFailureMapper.fromTurnFailure(event.code)
                        turnTimer.finishFor(serial, turnServedBy, ok = false, failure = failure)
                    }
                    // The phone only answers a turn the Mac produced nothing for, so this
                    // is itself evidence the link moved since the last check.
                    StreamEvent.ServedLocally -> {
                        turnServedBy = ServedBy.ON_DEVICE
                        linkStatusSource.recheck()
                    }
                    is StreamEvent.ServedBy -> servedModels.report(event.model)
                    // The chat the Mac made for this conversation: records still waiting follow it.
                    is StreamEvent.Delta ->
                        if (event.content.isNotEmpty()) turnTimer.markFor(serial, TurnStage.FIRST_BYTE)
                    StreamEvent.Done -> turnTimer.finishFor(serial, turnServedBy, ok = true, failure = null)
                    else -> Unit
                }
                _state.update { reduceStreamEvent(it, event) }
            }
        if (!progress.sawDone && _state.value.error == null) failTurn(history, serial)
        flushOutbox(progress.sawDone)
        if (progress.changedChats(boundNow = _state.value.selectedChatId != null)) chatManager.refresh()
        // A new chat's project gone from the Mac: the drawer drops it too.
        if (_state.value.error == PROJECT_GONE_NOTICE) chatOrganizer.loadProjects()
    }

    // The chat the Mac made for this conversation: records still waiting follow it.
    private suspend fun bindOutbox(
        key: String?,
        event: StreamEvent,
    ) {
        val queue = outbox ?: return
        if (key == null || event !is StreamEvent.Routed) return
        withContext(NonCancellable) { queue.bind(key, event.chatId, event.projectId) }
    }

    // The Mac filed a phone-handled exchange under a chat: a conversation still on that key and
    // still unbound joins it, as it would a completion's echo, so its next turn follows the chat.
    private fun adoptEcho(echo: LocalTurnEcho) {
        if (echo.key != conversationKey) return
        _state.update { reduceStreamEvent(it, StreamEvent.Routed(echo.projectId, echo.chatId)) }
    }

    private fun flushOutbox(turnFinished: Boolean) {
        if (turnFinished) outbox?.flush()
    }

    // A turn the stream never finished (a chat or project switch, a cleared ViewModel) is the
    // owner's interruption: not ok, no failure class. Called before the cancel, never from the
    // cancelled coroutine, which unwinds after the next turn has begun.
    private fun abandonTurn() {
        turnTimer.abandon(turnServedBy)
    }

    override fun onCleared() {
        abandonTurn()
        turnTimer.settle()
    }

    private fun failTurn(
        history: List<ChatMessage>,
        serial: Long,
    ) {
        retryHistory = history
        turnTimer.finishFor(serial, turnServedBy, ok = false, failure = LinkFailure.DROPPED)
        // A turn that died on the transport is exactly when the link may have moved (the
        // Mac slept, the network changed), so ask the source to re-check now instead of
        // leaving a bare error over a link the UI still claims is online.
        linkStatusSource.recheck()
        _state.update { reduceStreamEvent(it, StreamEvent.Failed(CONNECTION_LOST, null)) }
    }

    private fun loadWorkspace() {
        // Entering the screen is the other moment edge readiness can have changed since the
        // last check (the bundle was installed while the app was backgrounded).
        _state.update { it.copy(error = null, edgeFallbackReady = edgeReady()) }
        viewModelScope.launch {
            runCatching { projectsClient.projects() }
                .onSuccess { projects ->
                    _state.update { reduceProjectsLoaded(it, projects) }
                    ensureHistory(_state.value.selectedProjectId)
                }
                .onFailure { surfaceLoadFailure(it) }
        }
        chatOrganizer.loadProjects()
        chatManager.load()
    }

    private fun selectProject(projectId: String?) {
        if (projectId == _state.value.selectedProjectId) return
        abandonTurn()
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
        private const val TAG = "ConversationViewModel"
        private const val LOAD_FAILED = "Could not reach your Mac to load projects."

        /**
         * A [ViewModelProvider.Factory] that streams chat over the real iroh transport:
         * the tunneling client dials the Mac through the in-process sidecar, and projects
         * and history come from the offline-first sync mirror (docs/specs/sync.md section
         * 1) rather than canned data. Link status is the real [ProbingLinkStatusSource],
         * which reaches the Mac's own health probe over that same tunnel (issue #291).
         *
         * Before pairing there is no Mac to dial (dial trust comes only from pairing,
         * docs/specs/transport.md sections 4 and 5), so a turn fails with a prompt to
         * pair rather than dialing a hardcoded peer. The peer is read per turn, not
         * captured here: this ViewModel lives on the navigation start destination and
         * survives the trip to the pairing screen, so a pairing done mid-session takes
         * effect on the next message rather than the next launch.
         *
         * [origin] says which surface the conversation's turns come from: only the wake-word
         * overlay passes [ChatOrigin.WAKE], so its turns carry `X-Sotto-Origin: wake` and a chat
         * it starts stays out of the chat list (api.md 7.8). In-app voice mode and typed turns
         * share the app's ViewModel and send none.
         */
        fun transportFactory(
            context: Context,
            origin: ChatOrigin = ChatOrigin.APP,
        ): ViewModelProvider.Factory =
            viewModelFactory {
                initializer {
                    val store = MacPeerStore.forContext(context)
                    val socketPath = SidecarHost.socketPath(context)
                    val dataLinkEvents = LinkEventCollapser.dataPlane(context)
                    val edge = OnDeviceChatCompletionsClient(MediaPipeOnDeviceLlm.forContext(context))
                    val deliverer = StoreKeyDelivery.forContext(context)
                    val rotation = KeyRotation.forContext(context)
                    ConversationViewModel(
                        // Wrapped so a turn that failed, or a reply that landed while the app
                        // was away, reaches the user as a notification (issue #301). Inside that,
                        // the unlocking decorator delivers the store key to a Mac that locked
                        // mid-session and retries the turn (issue #363).
                        client =
                            AlertingChatCompletionsClient(
                                UnlockingChatCompletionsClient(
                                    PairingAwareChatCompletionsClient(
                                        socketPath = socketPath,
                                        edge = edge,
                                        origin = origin,
                                        linkEvents = dataLinkEvents,
                                        macPeer = store::load,
                                    ),
                                ) { deliverer.ensureUnlocked() },
                                Alerts.getInstance(context),
                            ),
                        projectsClient = SyncGraph.getInstance(context).projects,
                        linkStatusSource =
                            ProbingLinkStatusSource(
                                probe = SidecarHealthProbe(LocalSocketConnector(socketPath), store::load),
                                paired = { store.load() != null },
                                diagnostics = DiagnosticsLog.get(context),
                                deviceContext = AndroidDeviceContextSource(context),
                            ),
                        turnTimer =
                            TurnTimer(
                                DiagnosticsLog.get(context),
                                System::currentTimeMillis,
                                SystemClock::elapsedRealtime,
                            ),
                        sessionStore = InMemorySessionStateRepository(),
                        chatsClient = PairingAwareChatsClient(socketPath, store::load, dataLinkEvents),
                        // A phone that has never paired has no Mac to fall back from; it is
                        // in setup, not off-network, so it keeps the pairing prompt.
                        edgeReady = { store.load() != null && edge.isReady() },
                        // Deliver the key the moment the link comes up, so a Mac that booted
                        // locked is unlocked before the first turn (issue #363).
                        onLinkOnline = {
                            deliverer.ensureUnlocked()
                            // A pending key on a Mac that stayed unlocked is settled by asking it.
                            rotation.settlePending()
                            // A rotation whose confirm could not reach the Mac last time: tell it
                            // now, so its old-key copy of the database does not linger.
                            rotation.resumeOwedConfirm()
                        },
                        // The drawer's project groups and the default project come from the
                        // Mac's REST listing, resolved against the pairing state per call.
                        projectsRestClient = PairingAwareProjectsRestClient(socketPath, store::load, dataLinkEvents),
                        // The phone's quick commands. The matcher is built lazily from the shipped
                        // data file; a missing asset leaves every turn to the Mac.
                        fastPath = FastPathAssets.coordinator(context, DiagnosticsLog.get(context)),
                        // Phone-handled exchanges reach the Mac's chat through the process-wide outbox.
                        outbox = LocalTurnOutboxes.forContext(context),
                        origin = origin,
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
