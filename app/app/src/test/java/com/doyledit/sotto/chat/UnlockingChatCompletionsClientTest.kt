// SPDX-License-Identifier: AGPL-3.0-only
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
            turnId: String?,
            binding: ChatBinding?,
            think: Boolean,
        ): Flow<StreamEvent> {
            val i = calls.coerceAtMost(streams.size - 1)
            calls++
            return flowOf(*streams[i].toTypedArray())
        }
    }

    // The decorator takes a `suspend () -> Outcome`, so a test supplies the outcome directly
    // and needs no real vault or unlock client. [onProbe] records that the delivery step ran,
    // so a test can prove a non-locked error never triggers a wasted readiness probe.
    private fun decorator(
        delegate: ChatCompletionsClient,
        outcome: Outcome,
        onProbe: () -> Unit = {},
    ) = UnlockingChatCompletionsClient(delegate) {
        onProbe()
        outcome
    }

    /** A locked Mac: 503 whose body the transport client tagged `orchestrator_locked`. */
    private val lockedError =
        StreamEvent.Failed("the server returned HTTP 503", TunnelingChatCompletionsClient.ORCHESTRATOR_LOCKED)

    /** A genuine server error that is not a lock (a 500, say), which must never trigger delivery. */
    private val macHttpError =
        StreamEvent.Failed("the server returned HTTP 500", TunnelingChatCompletionsClient.MAC_HTTP_ERROR)

    @Test
    fun lockedTurnDeliversThenRetriesAndSucceeds() =
        runBlocking {
            val delegate =
                ScriptedClient(
                    listOf(
                        listOf(lockedError),
                        listOf(StreamEvent.RoleStarted, StreamEvent.Delta("ok"), StreamEvent.Done),
                    ),
                )

            val events = decorator(delegate, Outcome.Delivered).stream(prompt).toList()

            assertEquals(2, delegate.calls)
            assertTrue("the retry's success is what reaches the user", events.contains(StreamEvent.Done))
            assertTrue(events.none { it is StreamEvent.Failed })
        }

    @Test
    fun anAlreadyUnlockedMacAlsoRetries() =
        runBlocking {
            // Another caller (the on-connect trigger) unlocked the Mac between this turn's 503
            // and the decorator's probe, so the Mac is now ready and the turn can succeed.
            val delegate =
                ScriptedClient(
                    listOf(
                        listOf(lockedError),
                        listOf(StreamEvent.RoleStarted, StreamEvent.Delta("ok"), StreamEvent.Done),
                    ),
                )

            val events = decorator(delegate, Outcome.AlreadyUnlocked).stream(prompt).toList()

            assertEquals(2, delegate.calls)
            assertTrue(events.contains(StreamEvent.Done))
        }

    @Test
    fun aNonLockedServerErrorNeitherProbesNorRetries() =
        runBlocking {
            var probes = 0
            val delegate = ScriptedClient(listOf(listOf(macHttpError)))

            val events = decorator(delegate, Outcome.Delivered, onProbe = { probes++ }).stream(prompt).toList()

            assertEquals("a 500 is not a lock, so no retry", 1, delegate.calls)
            assertEquals("a 500 must not cost a readiness probe", 0, probes)
            assertEquals(listOf(macHttpError), events)
        }

    @Test
    fun aLockedTurnWhoseDeliveryFailsIsNotRetried() =
        runBlocking {
            val delegate = ScriptedClient(listOf(listOf(lockedError)))

            val events = decorator(delegate, Outcome.Failed).stream(prompt).toList()

            assertEquals(1, delegate.calls)
            assertEquals(listOf(lockedError), events)
        }

    @Test
    fun aHeldKeyMismatchSaysSoInsteadOfAnOpaqueServerError() =
        runBlocking {
            val delegate = ScriptedClient(listOf(listOf(lockedError)))

            val events = decorator(delegate, Outcome.KeyMismatch).stream(prompt).toList()

            assertEquals(1, delegate.calls)
            assertEquals(
                listOf(
                    StreamEvent.Failed(
                        "This phone's key does not match your Mac's data. Restore your key from your backup.",
                        TunnelingChatCompletionsClient.ORCHESTRATOR_LOCKED,
                    ),
                ),
                events,
            )
        }

    @Test
    fun aTurnThatAlreadyEmittedContentIsNeverRetried() =
        runBlocking {
            var probes = 0
            val partial = listOf(StreamEvent.RoleStarted, StreamEvent.Delta("par"), lockedError)
            val delegate = ScriptedClient(listOf(partial, partial))

            val events = decorator(delegate, Outcome.Delivered, onProbe = { probes++ }).stream(prompt).toList()

            assertEquals("no retry once bytes were shown", 1, delegate.calls)
            assertEquals("and no probe, since content short-circuits the check", 0, probes)
            assertEquals(partial, events)
        }

    @Test
    fun aServedByAloneDoesNotBlockTheRetry() =
        runBlocking {
            // ServedBy names the model, it shows no reply text, so it never makes a turn
            // unsafe to retry.
            val delegate =
                ScriptedClient(
                    listOf(
                        listOf(StreamEvent.ServedBy("gemma4:26b-mlx"), lockedError),
                        listOf(StreamEvent.RoleStarted, StreamEvent.Delta("ok"), StreamEvent.Done),
                    ),
                )

            val events = decorator(delegate, Outcome.Delivered).stream(prompt).toList()

            assertEquals(2, delegate.calls)
            assertTrue(events.none { it is StreamEvent.Failed })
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
