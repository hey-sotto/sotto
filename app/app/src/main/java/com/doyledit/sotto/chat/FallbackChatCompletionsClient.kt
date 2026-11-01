// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.FlowCollector
import kotlinx.coroutines.flow.emitAll
import kotlinx.coroutines.flow.flow

/**
 * Routes a turn to the Mac first and, only when the Mac produced nothing, to the phone's
 * own model.
 *
 * The Mac is always preferred: it runs the large tiers, owns the canonical store, and is
 * the only side that can run tools. The fallback is a safety net for the link being down
 * or the Mac being asleep, not a second opinion.
 *
 * Three rules make the reroute safe:
 *
 * 1. A turn that already streamed content keeps its (partial) reply and its failure. A
 *    second model resuming someone else's half-written sentence would splice two answers
 *    into one that neither model wrote. A turn the Mac already settled (a
 *    [StreamEvent.Completed] or [StreamEvent.Done]) is likewise final: the reducer has
 *    finalized that message, so anything appended after it would be dropped unrendered.
 * 2. Only an unreachable Mac reroutes. A [StreamEvent.Failed] carrying an `error.code` is
 *    the Mac answering with a refusal (docs/specs/api.md section 9), and answering it from
 *    a smaller model would relabel a deliberate error as an outage.
 * 3. A stream that ends with no terminal event at all counts as a dropped connection
 *    (docs/specs/api.md 9.2) and is eligible to reroute.
 *
 * @property primary the Mac-backed client.
 * @property local the on-device client, consulted only when it reports itself ready.
 */
class FallbackChatCompletionsClient(
    private val primary: ChatCompletionsClient,
    private val local: LocalCompletions,
) : ChatCompletionsClient {
    override fun stream(
        messages: List<ChatMessage>,
        voice: Boolean,
    ): Flow<StreamEvent> = stream(messages, voice, null, null)

    override fun stream(
        messages: List<ChatMessage>,
        voice: Boolean,
        turnId: String?,
    ): Flow<StreamEvent> = stream(messages, voice, turnId, null)

    override fun stream(
        messages: List<ChatMessage>,
        voice: Boolean,
        turnId: String?,
        binding: ChatBinding?,
    ): Flow<StreamEvent> =
        flow {
            val outcome = forwardPrimary(messages, voice, turnId, binding)
            when {
                // Settled by the Mac: never reroute, but do not swallow a failure that
                // arrived after the terminal chunk (a stream cut between it and [DONE]).
                outcome.settled -> outcome.failure?.let { emit(it) }
                outcome.canReroute && local.isReady() -> emitAll(local.stream(messages, voice))
                // No terminal event and nowhere to reroute to. The code matters: the
                // conversation reads it to decide the link is worth re-checking (#291), and
                // a stream that died with nothing at all is an unreachable Mac by
                // docs/specs/api.md 9.2, the same verdict [PrimaryOutcome.canReroute] made.
                else ->
                    emit(
                        outcome.failure
                            ?: StreamEvent.Failed(CONNECTION_LOST, TunnelingChatCompletionsClient.MAC_UNREACHABLE),
                    )
            }
        }

    /** Forward every primary event except a terminal failure, which is held for routing. */
    @Suppress("TooGenericExceptionCaught")
    private suspend fun FlowCollector<StreamEvent>.forwardPrimary(
        messages: List<ChatMessage>,
        voice: Boolean,
        turnId: String?,
        binding: ChatBinding?,
    ): PrimaryOutcome {
        var streamedContent = false
        var settled = false
        var failure: StreamEvent.Failed? = null
        try {
            primary.stream(messages, voice, turnId, binding).collect { event ->
                when (event) {
                    is StreamEvent.Failed -> failure = event
                    is StreamEvent.Delta -> {
                        streamedContent = true
                        emit(event)
                    }

                    StreamEvent.Done, is StreamEvent.Completed -> {
                        settled = true
                        emit(event)
                    }

                    // RoleStarted, Routed, and ServedBy are metadata: forwarded, but no reply
                    // text is shown yet, so the turn can still reroute. A Routed that arrived
                    // before a reroute still names the chat the Mac stored the user turn in.
                    else -> emit(event)
                }
            }
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (error: Throwable) {
            // A throw never reached the Mac at all, so it routes like an unreachable one.
            failure =
                StreamEvent.Failed(
                    error.message ?: CONNECTION_LOST,
                    TunnelingChatCompletionsClient.MAC_UNREACHABLE,
                )
        }
        return PrimaryOutcome(streamedContent = streamedContent, settled = settled, failure = failure)
    }

    /** What the Mac leg of the turn produced, which decides whether the phone answers. */
    private data class PrimaryOutcome(
        val streamedContent: Boolean,
        val settled: Boolean,
        val failure: StreamEvent.Failed?,
    ) {
        /**
         * True when the phone may answer instead: nothing was rendered yet, and either the
         * stream died without a terminal event or the Mac reported itself unreachable. A
         * failure carrying any other code came from a Mac that answered.
         */
        val canReroute: Boolean
            get() =
                !streamedContent &&
                    (failure == null || failure.code == TunnelingChatCompletionsClient.MAC_UNREACHABLE)
    }

    private companion object {
        const val CONNECTION_LOST = "The connection dropped before the reply finished."
    }
}
