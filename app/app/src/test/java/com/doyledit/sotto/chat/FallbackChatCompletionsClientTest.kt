// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flow
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.IOException

/**
 * The routing half of the off-network fallback (issue #290): the Mac answers whenever it
 * can, and only a turn that produced no content locally falls through to the on-device
 * model. Handing a half-streamed reply to a second model would splice two answers.
 */
class FallbackChatCompletionsClientTest {
    /** A primary that replays a canned event list, optionally throwing at the end. */
    private class ScriptedPrimary(
        private val events: List<StreamEvent>,
        private val thrown: Throwable? = null,
    ) : ChatCompletionsClient {
        var calls = 0

        override fun stream(
            messages: List<ChatMessage>,
            voice: Boolean,
            turnId: String?,
            binding: ChatBinding?,
            think: Boolean,
        ): Flow<StreamEvent> =
            flow {
                calls += 1
                events.forEach { emit(it) }
                thrown?.let { throw it }
            }
    }

    /** A local model that answers with one delta, or reports itself unusable. */
    private class ScriptedLocal(
        private val ready: Boolean = true,
    ) : LocalCompletions {
        var calls = 0
        var voiceCalls = 0
        val seenTurnIds = mutableListOf<String?>()
        val seenBindings = mutableListOf<ChatBinding?>()
        val seenThinks = mutableListOf<Boolean>()

        override fun isReady(): Boolean = ready

        override fun stream(
            messages: List<ChatMessage>,
            voice: Boolean,
            turnId: String?,
            binding: ChatBinding?,
            think: Boolean,
        ): Flow<StreamEvent> =
            flow {
                calls += 1
                seenTurnIds += turnId
                seenBindings += binding
                seenThinks += think
                if (voice) voiceCalls += 1
                emit(StreamEvent.ServedLocally)
                emit(StreamEvent.Delta("local answer"))
                emit(StreamEvent.Done)
            }
    }

    private val turn = listOf(ChatMessage(Role.User, "Are you there?"))

    private companion object {
        const val TUNNEL_DOWN = "the tunnel could not be opened"
        val UNREACHABLE = StreamEvent.Failed(TUNNEL_DOWN, TunnelingChatCompletionsClient.MAC_UNREACHABLE)
    }

    @Test
    fun forwardsAHealthyMacTurnAndNeverWakesTheLocalModel() =
        runBlocking {
            val local = ScriptedLocal()
            val client =
                FallbackChatCompletionsClient(
                    ScriptedPrimary(listOf(StreamEvent.RoleStarted, StreamEvent.Delta("Yes"), StreamEvent.Done)),
                    local,
                )

            val events = client.stream(turn, voice = false, turnId = null, binding = null, think = false).toList()

            assertEquals(listOf(StreamEvent.RoleStarted, StreamEvent.Delta("Yes"), StreamEvent.Done), events)
            assertEquals(0, local.calls)
            assertFalse(events.contains(StreamEvent.ServedLocally))
        }

    @Test
    fun answersOnDeviceWhenTheMacTurnFailsBeforeAnyContent() =
        runBlocking {
            val local = ScriptedLocal()
            val client =
                FallbackChatCompletionsClient(
                    ScriptedPrimary(listOf(StreamEvent.RoleStarted, UNREACHABLE)),
                    local,
                )

            val events = client.stream(turn, voice = false, turnId = null, binding = null, think = false).toList()

            assertEquals(1, local.calls)
            assertTrue(events.contains(StreamEvent.ServedLocally))
            assertEquals(listOf("local answer"), events.filterIsInstance<StreamEvent.Delta>().map { it.content })
            assertTrue("a recovered turn must not also report an error", events.none { it is StreamEvent.Failed })
        }

    @Test
    fun theLocalRerouteReceivesTheThinkFlagTurnIdAndBinding() =
        runBlocking {
            val local = ScriptedLocal()
            val bound = ChatBinding(chatId = "c-1", projectId = "p-default")
            val client = FallbackChatCompletionsClient(ScriptedPrimary(listOf(UNREACHABLE)), local)

            client.stream(turn, voice = false, turnId = "turn-9", binding = bound, think = true).toList()

            assertEquals(listOf<String?>("turn-9"), local.seenTurnIds)
            assertEquals(listOf<ChatBinding?>(bound), local.seenBindings)
            assertEquals(listOf(true), local.seenThinks)
        }

    @Test
    fun aServedByAloneDoesNotCountAsContent() =
        runBlocking {
            val local = ScriptedLocal()
            val client =
                FallbackChatCompletionsClient(
                    ScriptedPrimary(listOf(StreamEvent.ServedBy("gemma4:26b-mlx"), UNREACHABLE)),
                    local,
                )

            val events = client.stream(turn, voice = false, turnId = null, binding = null, think = false).toList()

            assertEquals(1, local.calls)
            assertTrue(events.contains(StreamEvent.ServedLocally))
            assertEquals(listOf("local answer"), events.filterIsInstance<StreamEvent.Delta>().map { it.content })
            assertTrue(events.none { it is StreamEvent.Failed })
        }

    @Test
    fun answersOnDeviceWhenTheMacStreamDropsWithoutATerminalEvent() =
        runBlocking {
            val local = ScriptedLocal()
            val client = FallbackChatCompletionsClient(ScriptedPrimary(listOf(StreamEvent.RoleStarted)), local)

            val events = client.stream(turn, voice = false, turnId = null, binding = null, think = false).toList()

            assertEquals(1, local.calls)
            assertEquals(StreamEvent.Done, events.last())
        }

    @Test
    fun answersOnDeviceWhenTheTransportThrows() =
        runBlocking {
            val local = ScriptedLocal()
            val primary = ScriptedPrimary(emptyList(), thrown = IOException("no route"))
            val client = FallbackChatCompletionsClient(primary, local)

            val events = client.stream(turn, voice = false, turnId = null, binding = null, think = false).toList()

            assertEquals(1, local.calls)
            assertTrue(events.contains(StreamEvent.ServedLocally))
        }

    @Test
    fun neverSplicesALocalReplyOntoAPartialMacReply() =
        runBlocking {
            val local = ScriptedLocal()
            val client =
                FallbackChatCompletionsClient(
                    ScriptedPrimary(listOf(StreamEvent.Delta("The answer is "), UNREACHABLE)),
                    local,
                )

            val events = client.stream(turn, voice = false, turnId = null, binding = null, think = false).toList()

            assertEquals("the half-written reply owns the turn", 0, local.calls)
            assertEquals(listOf("The answer is "), events.filterIsInstance<StreamEvent.Delta>().map { it.content })
            assertEquals(TUNNEL_DOWN, (events.last() as StreamEvent.Failed).message)
        }

    @Test
    fun surfacesTheMacFailureWhenNoEdgeBundleIsInstalled() =
        runBlocking {
            val local = ScriptedLocal(ready = false)
            val client = FallbackChatCompletionsClient(ScriptedPrimary(listOf(UNREACHABLE)), local)

            val events = client.stream(turn, voice = false, turnId = null, binding = null, think = false).toList()

            assertEquals(0, local.calls)
            assertEquals(UNREACHABLE, events.last())
        }

    @Test
    fun aDeadStreamWithNoEdgeBundleIsLabelledUnreachable() =
        runBlocking {
            // The primary produced nothing at all and there is no local model to reroute to.
            // The synthesized failure must carry the unreachable code, not a bare null: the
            // conversation reads that code to decide the link is worth re-checking (#291).
            val local = ScriptedLocal(ready = false)
            val client = FallbackChatCompletionsClient(ScriptedPrimary(emptyList()), local)

            val events = client.stream(turn, voice = false, turnId = null, binding = null, think = false).toList()

            val failure = events.last() as StreamEvent.Failed
            assertEquals(TunnelingChatCompletionsClient.MAC_UNREACHABLE, failure.code)
        }

    @Test
    fun keepsAServerErrorEnvelopeInsteadOfRerouting() =
        runBlocking {
            // A Mac that answered with an error was reachable. Rerouting would relabel its
            // refusal as an outage and answer a question the Mac deliberately declined.
            val local = ScriptedLocal()
            val refusal = StreamEvent.Failed("no such model", "model_not_found")
            val client = FallbackChatCompletionsClient(ScriptedPrimary(listOf(refusal)), local)

            val events = client.stream(turn, voice = false, turnId = null, binding = null, think = false).toList()

            assertEquals(0, local.calls)
            assertEquals(refusal, events.last())
        }

    @Test
    fun neverReroutesATurnTheMacAlreadyFinished() =
        runBlocking {
            // Completed finalizes the turn in the reducer, so a reply appended after it would
            // be dropped on the floor rather than rendered.
            val local = ScriptedLocal()
            val client = FallbackChatCompletionsClient(ScriptedPrimary(listOf(StreamEvent.Completed("stop"))), local)

            val events = client.stream(turn, voice = false, turnId = null, binding = null, think = false).toList()

            assertEquals(0, local.calls)
            assertEquals(StreamEvent.Completed("stop"), events.last())
        }

    @Test
    fun stillReportsAFailureThatArrivedAfterTheMacFinished() =
        runBlocking {
            // The Mac's stream can be cut between the terminal chunk and [DONE]. That turn is
            // final (do not reroute), but the failure still has to reach the user.
            val local = ScriptedLocal()
            val client =
                FallbackChatCompletionsClient(
                    ScriptedPrimary(listOf(StreamEvent.Completed("stop"), UNREACHABLE)),
                    local,
                )

            val events = client.stream(turn, voice = false, turnId = null, binding = null, think = false).toList()

            assertEquals(0, local.calls)
            assertEquals(UNREACHABLE, events.last())
        }

    @Test
    fun fallbackToOnDeviceIgnoresThinkSilently() =
        runBlocking {
            // The phone's model has no thinking channel: a thinking turn that falls back streams
            // the local answer and raises no error about the flag.
            val local = ScriptedLocal()
            val client = FallbackChatCompletionsClient(ScriptedPrimary(listOf(UNREACHABLE)), local)

            val events = client.stream(turn, voice = false, turnId = null, binding = null, think = true).toList()

            assertEquals(1, local.calls)
            assertTrue(events.contains(StreamEvent.ServedLocally))
            assertEquals(listOf("local answer"), events.filterIsInstance<StreamEvent.Delta>().map { it.content })
            assertTrue("thinking must not fail the fallback", events.none { it is StreamEvent.Failed })
        }

    @Test
    fun carriesVoiceModeIntoTheLocalTurn() =
        runBlocking {
            val local = ScriptedLocal()
            val client = FallbackChatCompletionsClient(ScriptedPrimary(listOf(UNREACHABLE)), local)

            client.stream(turn, voice = true, turnId = null, binding = null, think = false).toList()

            assertEquals(1, local.voiceCalls)
        }
}
