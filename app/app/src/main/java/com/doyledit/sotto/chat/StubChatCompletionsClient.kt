// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flow

/**
 * A placeholder [ChatCompletionsClient] that emits a short canned reply, fragment by
 * fragment, so the conversation screen renders streamed tokens before the real iroh
 * transport lands. It follows the section 8.3 event order (role, content deltas,
 * terminal, done) so swapping in the real client changes nothing upstream.
 */
object StubChatCompletionsClient : ChatCompletionsClient {
    private const val FRAGMENT_DELAY_MS = 60L
    private val fragments =
        listOf(
            "This is a ",
            "placeholder reply. ",
            "The real answer will ",
            "stream from your Mac ",
            "over the private link.",
        )

    // A canned reply has no Mac behind it, so the turn id, the chat binding and the think flag
    // are ignored.
    override fun stream(
        messages: List<ChatMessage>,
        voice: Boolean,
        turnId: String?,
        binding: ChatBinding?,
        think: Boolean,
    ): Flow<StreamEvent> =
        flow {
            emit(StreamEvent.RoleStarted)
            for (fragment in fragments) {
                delay(FRAGMENT_DELAY_MS)
                emit(StreamEvent.Delta(fragment))
            }
            emit(StreamEvent.Completed("stop"))
            emit(StreamEvent.Done)
        }
}
