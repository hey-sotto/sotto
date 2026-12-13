// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import com.doyledit.sotto.storekey.KEY_MISMATCH_MESSAGE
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
 * [TunnelingChatCompletionsClient.ORCHESTRATOR_LOCKED] and no preceding delta. Keying off
 * that specific code means a genuine 4xx/5xx (a `mac_http_error`) never triggers a wasted
 * readiness probe. The "no content yet" shape is what makes the retry safe: nothing has been
 * emitted to un-emit.
 *
 * The retry runs when the delivery reports [Outcome.Delivered] (this decorator unlocked the
 * Mac) or [Outcome.AlreadyUnlocked] (another caller, for example the on-connect trigger,
 * unlocked it in the meantime, so the Mac is now ready and the turn can succeed).
 *
 * A delivery that reports [Outcome.KeyMismatch] fails the turn with the key-mismatch sentence
 * instead of the server's opaque error.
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
        turnId: String?,
        binding: ChatBinding?,
        think: Boolean,
    ): Flow<StreamEvent> =
        flow {
            var contentEmitted = false
            var failure: StreamEvent.Failed? = null
            delegate.stream(messages, voice, turnId, binding, think).collect { event ->
                if (event is StreamEvent.Failed) {
                    failure = event
                } else {
                    if (event.isContent()) contentEmitted = true
                    emit(event)
                }
            }

            val pending = failure ?: return@flow
            val outcome =
                if (!contentEmitted && pending.code == TunnelingChatCompletionsClient.ORCHESTRATOR_LOCKED) {
                    ensureUnlocked()
                } else {
                    null
                }
            when (outcome) {
                Outcome.Delivered, Outcome.AlreadyUnlocked ->
                    emitAll(delegate.stream(messages, voice, turnId, binding, think))
                // The Mac refused this phone's key: say so, rather than the opaque HTTP 503. The
                // code stays, so the alerting and fallback decorators treat the turn as before.
                Outcome.KeyMismatch -> emit(StreamEvent.Failed(KEY_MISMATCH_MESSAGE, pending.code))
                else -> emit(pending)
            }
        }

    /**
     * Whether an event represents shown reply content, which a retry could not un-show.
     * [StreamEvent.ServedBy] is metadata (the retry reports its own), so it never counts.
     */
    private fun StreamEvent.isContent(): Boolean =
        this is StreamEvent.RoleStarted ||
            this is StreamEvent.Delta ||
            this is StreamEvent.Completed ||
            this is StreamEvent.ServedLocally
}
