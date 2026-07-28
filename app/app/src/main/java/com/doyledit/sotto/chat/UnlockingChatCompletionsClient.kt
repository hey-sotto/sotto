// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import com.doyledit.sotto.storekey.Outcome
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.emitAll
import kotlinx.coroutines.flow.flow

/**
 * Wraps a [ChatCompletionsClient] and recovers a turn that hit a locked Mac. When a turn
 * fails on a server error before any content was shown, it asks [ensureUnlocked] to deliver
 * the store key; if that delivered the key (the Mac really was locked), it streams the turn
 * once more, now against an unlocked Mac.
 *
 * A locked Mac answers `503 orchestrator_locked` before any SSE content, which the tunneling
 * client surfaces as a single [StreamEvent.Failed] with code
 * [TunnelingChatCompletionsClient.MAC_HTTP_ERROR] and no preceding delta. That "no content
 * yet" shape is exactly when a retry is safe: nothing has been emitted to un-emit. The
 * delivery step itself is authoritative about whether the Mac was locked (it probes
 * readiness), so this decorator does not need to parse the 503 body.
 *
 * Placed below [AlertingChatCompletionsClient] in the chain so a turn that is transparently
 * recovered never raises a "turn failed" notification.
 *
 * Arguments:
 *     delegate: The client that actually streams the turn.
 *     ensureUnlocked: Delivers the key only if the Mac is locked, returning the outcome.
 */
class UnlockingChatCompletionsClient(
    private val delegate: ChatCompletionsClient,
    private val ensureUnlocked: suspend () -> Outcome,
) : ChatCompletionsClient {
    override fun stream(
        messages: List<ChatMessage>,
        voice: Boolean,
    ): Flow<StreamEvent> =
        flow {
            var contentEmitted = false
            var failure: StreamEvent.Failed? = null
            delegate.stream(messages, voice).collect { event ->
                if (event is StreamEvent.Failed) {
                    failure = event
                } else {
                    if (event.isContent()) contentEmitted = true
                    emit(event)
                }
            }

            val pending = failure ?: return@flow
            if (!contentEmitted && pending.code == TunnelingChatCompletionsClient.MAC_HTTP_ERROR &&
                ensureUnlocked() == Outcome.Delivered
            ) {
                emitAll(delegate.stream(messages, voice))
            } else {
                emit(pending)
            }
        }

    /** Whether an event represents shown reply content, which a retry could not un-show. */
    private fun StreamEvent.isContent(): Boolean =
        this is StreamEvent.RoleStarted ||
            this is StreamEvent.Delta ||
            this is StreamEvent.Completed ||
            this is StreamEvent.ServedLocally
}
