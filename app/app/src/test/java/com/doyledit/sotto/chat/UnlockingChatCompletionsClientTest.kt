// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import com.doyledit.sotto.storekey.Outcome
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class UnlockingChatCompletionsClientTest {
    private val prompt = listOf(ChatMessage(Role.User, "hi"))

    /** A delegate that replays a scripted stream per call, to prove the retry behaviour. */
    private class ScriptedClient(private val streams: List<List<StreamEvent>>) : ChatCompletionsClient {
        var calls = 0

        override fun stream(
            messages: List<ChatMessage>,
            voice: Boolean,
        ): Flow<StreamEvent> {
            val i = calls.coerceAtMost(streams.size - 1)
            calls++
            return flowOf(*streams[i].toTypedArray())
        }
    }

    // The decorator takes a `suspend () -> Outcome`, so a test supplies the outcome directly
    // and needs no real vault or unlock client.
    private fun decorator(
        delegate: ChatCompletionsClient,
        outcome: Outcome,
    ) = UnlockingChatCompletionsClient(delegate) { outcome }

    private val serverError =
        StreamEvent.Failed("the server returned HTTP 503", TunnelingChatCompletionsClient.MAC_HTTP_ERROR)

    @Test
    fun lockedTurnDeliversThenRetriesAndSucceeds() =
        runBlocking {
            val delegate =
                ScriptedClient(
                    listOf(
                        listOf(serverError),
                        listOf(StreamEvent.RoleStarted, StreamEvent.Delta("ok"), StreamEvent.Done),
                    ),
                )

            val events = decorator(delegate, Outcome.Delivered).stream(prompt).toList()

            assertEquals(2, delegate.calls)
            assertTrue("the retry's success is what reaches the user", events.contains(StreamEvent.Done))
            assertTrue(events.none { it is StreamEvent.Failed })
        }

    @Test
    fun aServerErrorThatIsNotLockedIsNotRetried() =
        runBlocking {
            val delegate = ScriptedClient(listOf(listOf(serverError)))

            val events = decorator(delegate, Outcome.NotLocked).stream(prompt).toList()

            assertEquals(1, delegate.calls)
            assertEquals(listOf(serverError), events)
        }

    @Test
    fun aTurnThatAlreadyEmittedContentIsNeverRetried() =
        runBlocking {
            val partial = listOf(StreamEvent.RoleStarted, StreamEvent.Delta("par"), serverError)
            val delegate = ScriptedClient(listOf(partial, partial))

            val events = decorator(delegate, Outcome.Delivered).stream(prompt).toList()

            assertEquals("no retry once bytes were shown", 1, delegate.calls)
            assertEquals(partial, events)
        }

    @Test
    fun aSuccessfulTurnPassesThroughUntouched() =
        runBlocking {
            val ok = listOf(StreamEvent.RoleStarted, StreamEvent.Delta("hey"), StreamEvent.Done)
            val delegate = ScriptedClient(listOf(ok))

            val events = decorator(delegate, Outcome.Delivered).stream(prompt).toList()

            assertEquals(1, delegate.calls)
            assertEquals(ok, events)
        }
}
