// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import com.doyledit.sotto.diagnostics.LinkEventCollapser
import com.doyledit.sotto.transport.LocalSocketConnector
import com.doyledit.sotto.transport.MacPeer
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flowOf

/**
 * The [ChatCompletionsClient] for a phone that has not paired with a Mac yet. Every
 * turn fails immediately with a message pointing at pairing.
 *
 * Dial trust comes only from pairing (docs/specs/transport.md sections 4 and 5), so
 * before it there is no NodeId to dial and nothing to fall back to. Failing the turn
 * out loud is the honest answer: the alternative, a canned local reply, would read as
 * the Mac having answered.
 */
object UnpairedChatCompletionsClient : ChatCompletionsClient {
    /** The error code carried on the failure, so the UI can special-case the prompt. */
    const val NOT_PAIRED = "not_paired"

    private const val MESSAGE = "Pair with your Mac in Settings to start a conversation."

    // There is no Mac to send the turn id, the chat binding or the think flag to, so all three
    // are ignored.
    override fun stream(
        messages: List<ChatMessage>,
        voice: Boolean,
        turnId: String?,
        binding: ChatBinding?,
        think: Boolean,
    ): Flow<StreamEvent> = flowOf(StreamEvent.Failed(MESSAGE, NOT_PAIRED))
}

/** Builds the completions client for a pairing state; [completionsClientFor] in production. */
typealias DelegateFactory =
    (MacPeer?, String, LocalCompletions?, ChatOrigin, LinkEventCollapser) -> ChatCompletionsClient

/**
 * The conversation's completions client, resolved against the pairing state on every
 * turn rather than once at construction.
 *
 * The conversation ViewModel is built on the navigation start destination and survives
 * the trip to the pairing screen and back, so a client that captured the peer up front
 * would keep failing turns after a successful pairing until the process restarts.
 *
 * @property socketPath the in-process sidecar's control socket path.
 * @property edge the on-device fallback, or null on a build without one.
 * @property origin the surface this conversation's turns come from (the wake overlay's sends
 *     `X-Sotto-Origin: wake`; every other surface sends none).
 * @property linkEvents where each turn's link outcome is recorded in the diagnostics log.
 * @property buildDelegate builds the client for a pairing state; a test injects a recorder.
 * @property macPeer reads the currently paired Mac, or null when unpaired.
 */
class PairingAwareChatCompletionsClient(
    private val socketPath: String,
    private val edge: LocalCompletions? = null,
    private val origin: ChatOrigin = ChatOrigin.APP,
    private val linkEvents: LinkEventCollapser = LinkEventCollapser.None,
    private val buildDelegate: DelegateFactory = ::completionsClientFor,
    private val macPeer: () -> MacPeer?,
) : ChatCompletionsClient {
    /** The client this turn streams through, for the pairing state right now. */
    fun delegate(): ChatCompletionsClient = buildDelegate(macPeer(), socketPath, edge, origin, linkEvents)

    override fun stream(
        messages: List<ChatMessage>,
        voice: Boolean,
        turnId: String?,
        binding: ChatBinding?,
        think: Boolean,
    ): Flow<StreamEvent> = delegate().stream(messages, voice, turnId, binding, think)
}

/**
 * The drawer's chat-management client, resolved against the pairing state on every call
 * for the same reason as [PairingAwareChatCompletionsClient].
 *
 * @property socketPath the in-process sidecar's control socket path.
 * @property macPeer reads the currently paired Mac, or null when unpaired.
 * @property linkEvents where each request's outcome is recorded in the diagnostics log.
 */
class PairingAwareChatsClient(
    private val socketPath: String,
    private val macPeer: () -> MacPeer?,
    private val linkEvents: LinkEventCollapser = LinkEventCollapser.None,
) : ChatsClient {
    /** The client this call runs against, for the pairing state right now. */
    fun delegate(): ChatsClient = chatsClientFor(macPeer(), socketPath, linkEvents)

    override suspend fun list(hidden: HiddenFilter): List<Chat> = delegate().list(hidden)

    override suspend fun listInProject(
        projectId: String,
        hidden: HiddenFilter,
    ): List<Chat> = delegate().listInProject(projectId, hidden)

    override suspend fun rename(
        id: String,
        title: String?,
    ): Chat = delegate().rename(id, title)

    override suspend fun delete(id: String) = delegate().delete(id)

    override suspend fun messages(id: String): List<ChatMessage> = delegate().messages(id)

    override suspend fun update(
        id: String,
        pinned: Boolean?,
        hidden: Boolean?,
        shared: Boolean?,
        projectId: String?,
    ): Chat = delegate().update(id, pinned, hidden, shared, projectId)

    override suspend fun warm(id: String) = delegate().warm(id)
}

/**
 * Select the completions client for one pairing state: the real tunneling client once a
 * Mac is paired, the unpaired failure client before that.
 *
 * Once paired, the tunneling client is wrapped in [FallbackChatCompletionsClient] so a turn
 * the Mac cannot answer falls through to the phone's own model (issue #290). Before
 * pairing there is nothing to fall back *from*: that phone is mid-setup, not off-network,
 * so it keeps the pairing prompt rather than quietly answering from a small local model.
 *
 * @param macPeer the paired Mac, or null when this phone has not paired.
 * @param socketPath the in-process sidecar's control socket path.
 * @param edge the on-device fallback, or null when the build has none.
 * @param origin the surface the conversation's turns come from.
 * @param linkEvents where each turn's link outcome is recorded in the diagnostics log.
 * @return the client the conversation should stream through.
 */
fun completionsClientFor(
    macPeer: MacPeer?,
    socketPath: String,
    edge: LocalCompletions? = null,
    origin: ChatOrigin = ChatOrigin.APP,
    linkEvents: LinkEventCollapser = LinkEventCollapser.None,
): ChatCompletionsClient =
    macPeer?.let { peer ->
        val tunneling =
            TunnelingChatCompletionsClient(
                connector = LocalSocketConnector(socketPath),
                macPeer = peer,
                origin = origin,
                linkEvents = linkEvents,
            )
        edge?.let { FallbackChatCompletionsClient(tunneling, it) } ?: tunneling
    } ?: UnpairedChatCompletionsClient

/**
 * Select the chat-management client for the current pairing state. Unpaired, chat
 * management stays local and empty: there is no Mac holding the canonical chats.
 *
 * @param macPeer the paired Mac, or null when this phone has not paired.
 * @param socketPath the in-process sidecar's control socket path.
 * @param linkEvents where each request's outcome is recorded in the diagnostics log.
 * @return the client the drawer lists chats through.
 */
fun chatsClientFor(
    macPeer: MacPeer?,
    socketPath: String,
    linkEvents: LinkEventCollapser = LinkEventCollapser.None,
): ChatsClient =
    macPeer?.let {
        TunnelingChatsClient(connector = LocalSocketConnector(socketPath), macPeer = it, linkEvents = linkEvents)
    } ?: StubChatsClient
