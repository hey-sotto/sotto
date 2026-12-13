// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import com.doyledit.sotto.notify.AlertCenter
import com.doyledit.sotto.notify.AlertSlot
import com.doyledit.sotto.notify.RecordingNotifier
import com.doyledit.sotto.notify.SottoAlert
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.FlowCollector
import kotlinx.coroutines.flow.flow
import kotlinx.coroutines.flow.take
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Unit tests for [AlertingChatCompletionsClient], the decorator that notifies the user about a
 * turn they are not watching that could not finish (issue #301). A finished reply raises nothing.
 * Every event still passes through untouched, so the conversation state is unaffected.
 */
class AlertingChatCompletionsClientTest {
    private val notifier = RecordingNotifier()

    /** A client whose every call replays [body] as its stream. */
    private fun scripted(body: suspend FlowCollector<StreamEvent>.() -> Unit): ChatCompletionsClient =
        object : ChatCompletionsClient {
            override fun stream(
                messages: List<ChatMessage>,
                voice: Boolean,
                turnId: String?,
                binding: ChatBinding?,
                think: Boolean,
            ): Flow<StreamEvent> = flow(body)
        }

    private fun alerting(vararg events: StreamEvent): AlertingChatCompletionsClient {
        return AlertingChatCompletionsClient(scripted { events.forEach { emit(it) } }, AlertCenter(notifier))
    }

    private suspend fun Flow<StreamEvent>.drain(): List<StreamEvent> = toList()

    private val history = listOf(ChatMessage(Role.User, "What's the weather?"))

    @Test
    fun aFinishedReplyRaisesNothing() =
        runTest {
            // The reply is already spoken (voice) or on screen (chat); a per-reply notification
            // was pure noise and has been removed.
            val client = alerting(StreamEvent.Delta("It is "), StreamEvent.Delta("raining."), StreamEvent.Done)

            client.stream(history, voice = false).drain()

            assertTrue("a completed reply notifies nothing", notifier.posted.isEmpty())
        }

    @Test
    fun everyEventStillReachesTheConversation() =
        runTest {
            val events = arrayOf(StreamEvent.RoleStarted, StreamEvent.Delta("hi"), StreamEvent.Done)
            val client = alerting(*events)

            assertEquals(events.toList(), client.stream(history, voice = false).drain())
        }

    @Test
    fun anEmptyReplyRaisesNothing() =
        runTest {
            val client = alerting(StreamEvent.RoleStarted, StreamEvent.Done)

            client.stream(history, voice = false).drain()

            assertTrue("there is nothing to show", notifier.posted.isEmpty())
        }

    @Test
    fun aRefusedTurnAlertsWithTheMacsOwnWords() =
        runTest {
            val client = alerting(StreamEvent.Failed("The model is still loading.", "model_unavailable"))

            client.stream(history, voice = false).drain()

            assertEquals(SottoAlert.TurnFailed("The model is still loading."), notifier.posted.single())
        }

    @Test
    fun aStreamThatEndedWithoutDoneAlertsAsADroppedConnection() =
        runTest {
            // docs/specs/api.md 9.2: no [DONE] means the turn did not finish, however clean the
            // end of the flow looked.
            val client = alerting(StreamEvent.RoleStarted, StreamEvent.Delta("It is "))

            client.stream(history, voice = false).drain()

            assertEquals(SottoAlert.TurnFailed(CONNECTION_LOST), notifier.posted.single())
        }

    @Test
    fun aFailedTurnIsAnnouncedOnlyOnce() =
        runTest {
            // A Failed event ends the turn, and the stream then ends without a [DONE]; that is
            // one failure, not two.
            val client = alerting(StreamEvent.Failed("The model is still loading.", "model_unavailable"))

            client.stream(history, voice = false).drain()

            assertEquals(1, notifier.posted.size)
        }

    @Test
    fun aTurnThatThrewAlertsAndStillPropagates() =
        runTest {
            val client =
                AlertingChatCompletionsClient(
                    scripted { throw IllegalStateException("the socket died") },
                    AlertCenter(notifier),
                )

            val thrown =
                runCatching { client.stream(history, voice = false).drain() }.exceptionOrNull()

            assertTrue("the ViewModel still fails the turn itself", thrown is IllegalStateException)
            assertEquals(SottoAlert.TurnFailed(CONNECTION_LOST), notifier.posted.single())
        }

    @Test
    fun aTurnTheUserAbandonedAlertsNothing() =
        runTest {
            // A barge-in, a project switch, or a new message cancels the collection mid-stream.
            // The user did that; telling them their turn failed would be nonsense.
            val client = alerting(StreamEvent.RoleStarted, StreamEvent.Delta("It is "))

            client.stream(history, voice = false).take(1).drain()

            assertTrue(notifier.posted.isEmpty())
        }

    @Test
    fun startingATurnClearsTheStaleFailure() =
        runTest {
            val client = alerting(StreamEvent.Delta("hi"), StreamEvent.Done)

            client.stream(history, voice = false).drain()

            assertTrue("the user is acting on it right now", AlertSlot.TURN_FAILED in notifier.cleared)
        }
}
