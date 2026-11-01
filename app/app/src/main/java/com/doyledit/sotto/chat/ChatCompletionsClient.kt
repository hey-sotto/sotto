// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import kotlinx.coroutines.flow.Flow

/**
 * Source of a streamed chat completion.
 *
 * The conversation ViewModel depends only on this narrow interface, not on the
 * transport. The real implementation will `POST /v1/chat/completions` with
 * `stream: true` through the iroh sidecar (docs/specs/api.md, docs/specs/transport.md)
 * and decode the SSE body with [ChatStreamParser]; tests supply a fake that emits a
 * canned sequence of [StreamEvent]s.
 *
 * The returned flow must emit a [StreamEvent.Done] when the stream ends cleanly. A
 * flow that completes without [StreamEvent.Done] (and without a [StreamEvent.Failed])
 * is treated by the collector as a dropped connection, per docs/specs/api.md 9.2.
 */
interface ChatCompletionsClient {
    /**
     * Streams the assistant reply for the given conversation.
     *
     * @param messages the full conversation so far, oldest first, ending with the new
     *     user message.
     * @param voice true when the reply will be spoken (voice mode), so the server uses
     *     its plain, brief spoken persona instead of the Markdown text persona.
     * @return a cold flow of decoded stream events for the assistant's reply.
     */
    fun stream(
        messages: List<ChatMessage>,
        voice: Boolean = false,
    ): Flow<StreamEvent>

    /**
     * Streams the assistant reply for a turn that may carry its own turn id.
     *
     * A voice surface mints a fresh id for each spoken send and the transport sends it as
     * `X-Sotto-Turn-Id`, so the Mac stamps that turn's `tool.invoke` frames with it and the
     * surface can tell its own turn's confirmations from anyone else's (docs/specs/tools.md
     * section 3.4). A typed send passes null. A client with no Mac behind it (the on-device
     * model, a stub) ignores the id, which is this default; a decorator must forward it.
     *
     * @param messages the full conversation so far, oldest first.
     * @param voice true when the reply will be spoken.
     * @param turnId the voice surface's turn id, or null for a typed send.
     * @return a cold flow of decoded stream events for the assistant's reply.
     */
    fun stream(
        messages: List<ChatMessage>,
        voice: Boolean,
        turnId: String?,
    ): Flow<StreamEvent> = stream(messages, voice)

    /**
     * Streams the assistant reply for a turn of a conversation bound to a chat on the Mac.
     *
     * The transport sends [binding] as the `X-Sotto-Chat-Id` and `X-Sotto-Project-Id`
     * headers (docs/specs/api.md 7.1), so the turn appends to that chat; a null binding sends
     * neither, and the Mac starts a new chat and echoes its ids as a [StreamEvent.Routed]
     * (issue #444). A client with no Mac behind it ignores the binding, which is this
     * default; a decorator must forward it.
     *
     * @param messages the full conversation so far, oldest first.
     * @param voice true when the reply will be spoken.
     * @param turnId the voice surface's turn id, or null for a typed send.
     * @param binding the chat this conversation is bound to, or null for a new conversation.
     * @return a cold flow of decoded stream events for the assistant's reply.
     */
    fun stream(
        messages: List<ChatMessage>,
        voice: Boolean,
        turnId: String?,
        binding: ChatBinding?,
    ): Flow<StreamEvent> = stream(messages, voice, turnId)
}
