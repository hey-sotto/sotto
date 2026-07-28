// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import com.doyledit.sotto.notify.AlertSink
import com.doyledit.sotto.notify.AlertSlot
import com.doyledit.sotto.notify.SottoAlert
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.emitAll
import kotlinx.coroutines.flow.flow
import kotlinx.coroutines.flow.onCompletion
import kotlinx.coroutines.flow.onEach

/** What a turn that died on the transport is reported as, in the banner and in the alert. */
const val CONNECTION_LOST: String = "The connection dropped before the reply finished."

/**
 * Wraps a [ChatCompletionsClient] and notifies the user about the turn they are not watching
 * (issue #301): the reply that landed while they were elsewhere, and the turn that could not
 * finish. Both are suppressed by the alert center while the app is on screen, where the
 * transcript and the error line already say the same thing.
 *
 * A decorator over the client seam rather than a branch in [ConversationViewModel], because the
 * stream is where a turn's outcome actually resolves and because the ViewModel's constructor and
 * lifecycle are already carrying enough. It observes and passes through: every event reaches the
 * conversation untouched, and a throw still propagates so the ViewModel's own failure handling
 * is unchanged.
 *
 * Arguments:
 *     delegate: The client that actually streams the turn.
 *     alerts: Where the reply and failure notifications go.
 */
class AlertingChatCompletionsClient(
    private val delegate: ChatCompletionsClient,
    private val alerts: AlertSink,
) : ChatCompletionsClient {
    override fun stream(
        messages: List<ChatMessage>,
        voice: Boolean,
    ): Flow<StreamEvent> =
        flow {
            // A turn is starting, so any failure notification from the last one is stale: the
            // user is acting on it right now (or retried it, which is the same thing).
            alerts.resolve(AlertSlot.TURN_FAILED)
            val reply = StringBuilder()
            var settled = false
            emitAll(
                delegate
                    .stream(messages, voice)
                    .onEach { event ->
                        when (event) {
                            is StreamEvent.Delta -> reply.append(event.content)
                            is StreamEvent.Failed -> {
                                settled = true
                                alerts.raise(SottoAlert.TurnFailed(event.message))
                            }
                            StreamEvent.Done -> {
                                settled = true
                                announce(reply.toString())
                            }
                            else -> Unit
                        }
                    }
                    .onCompletion { cause ->
                        // An unsettled turn is a dropped connection, whether the stream threw or
                        // just ended without a [DONE] (docs/specs/api.md 9.2). A cancellation is
                        // not: that is a barge-in or a project switch, which the user caused.
                        if (!settled && cause !is CancellationException) {
                            alerts.raise(SottoAlert.TurnFailed(CONNECTION_LOST))
                        }
                    },
            )
        }

    /** Announce a finished reply, unless it is blank: there would be nothing to show. */
    private fun announce(reply: String) {
        if (reply.isNotBlank()) alerts.raise(SottoAlert.AssistantReplied(reply))
    }
}
