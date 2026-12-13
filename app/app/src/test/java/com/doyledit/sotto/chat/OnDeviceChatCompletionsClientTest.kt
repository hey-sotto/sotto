// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import com.doyledit.sotto.llm.GemmaPrompt
import com.doyledit.sotto.llm.OnDeviceLlm
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flow
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The on-device client has to look exactly like a server turn to the ViewModel (the same
 * [StreamEvent] sequence) while being honest about who answered. These pin the envelope.
 */
class OnDeviceChatCompletionsClientTest {
    /** A scripted [OnDeviceLlm] that records the rendered prompt it was handed. */
    private class FakeLlm(
        private val chunks: List<String> = emptyList(),
        private val ready: Boolean = true,
        private val failure: Throwable? = null,
    ) : OnDeviceLlm {
        val prompts = mutableListOf<String>()

        override fun isReady(): Boolean = ready

        override fun generate(prompt: String): Flow<String> =
            flow {
                prompts += prompt
                failure?.let { throw it }
                chunks.forEach { emit(it) }
            }
    }

    @Test
    fun streamsTheLocalReplyAsAnOrdinaryCompletion() =
        runBlocking {
            val client = OnDeviceChatCompletionsClient(FakeLlm(listOf("Half ", "past two.")))

            val events = client.stream(listOf(ChatMessage(Role.User, "What time is it?"))).toList()

            assertEquals(StreamEvent.ServedLocally, events.first())
            assertEquals(StreamEvent.RoleStarted, events[1])
            assertEquals(listOf("Half ", "past two."), events.filterIsInstance<StreamEvent.Delta>().map { it.content })
            assertEquals("stop", (events[events.lastIndex - 1] as StreamEvent.Completed).finishReason)
            assertEquals(StreamEvent.Done, events.last())
        }

    @Test
    fun failsCleanlyWhenTheEdgeBundleIsNotInstalled() =
        runBlocking {
            val client = OnDeviceChatCompletionsClient(FakeLlm(ready = false))

            val events = client.stream(listOf(ChatMessage(Role.User, "Hi"))).toList()

            val failed = events.single() as StreamEvent.Failed
            assertEquals(OnDeviceChatCompletionsClient.EDGE_MODEL_UNAVAILABLE, failed.code)
            assertFalse("an unanswered turn is never marked on-device", events.contains(StreamEvent.ServedLocally))
            assertFalse(client.isReady())
        }

    @Test
    fun surfacesARuntimeFailureAsATerminalFailure() =
        runBlocking {
            val client = OnDeviceChatCompletionsClient(FakeLlm(failure = IllegalStateException("out of memory")))

            val events = client.stream(listOf(ChatMessage(Role.User, "Hi"))).toList()

            val failed = events.last() as StreamEvent.Failed
            assertTrue(failed.message.contains("out of memory"))
            assertTrue(events.none { it is StreamEvent.Done })
        }

    @Test
    fun rendersTheConversationIntoTheGemmaTurnTemplate() =
        runBlocking {
            val llm = FakeLlm(listOf("ok"))
            val client = OnDeviceChatCompletionsClient(llm)

            client
                .stream(
                    listOf(
                        ChatMessage(Role.User, "Hi"),
                        ChatMessage(Role.Assistant, "Hello"),
                        ChatMessage(Role.User, "Again"),
                    ),
                ).toList()

            val prompt = llm.prompts.single()
            assertTrue(prompt.contains("<start_of_turn>model\nHello<end_of_turn>"))
            assertTrue(prompt.contains("Again"))
            assertTrue(prompt.endsWith("<start_of_turn>model\n"))
        }

    @Test
    fun asksForPlainSpeechInVoiceMode() =
        runBlocking {
            val llm = FakeLlm(listOf("ok"))

            OnDeviceChatCompletionsClient(llm).stream(listOf(ChatMessage(Role.User, "Hi")), voice = true).toList()

            assertTrue(llm.prompts.single().contains(GemmaPrompt.VOICE_PREAMBLE))
        }

    @Test
    fun neverLeaksTurnMarkersIntoTheTranscript() =
        runBlocking {
            val client = OnDeviceChatCompletionsClient(FakeLlm(listOf("Done", "<end_of_turn>")))

            val events = client.stream(listOf(ChatMessage(Role.User, "Hi"))).toList()

            assertEquals(listOf("Done"), events.filterIsInstance<StreamEvent.Delta>().map { it.content })
        }

    @Test
    fun stripsATurnMarkerSplitAcrossGeneratedFragments() =
        runBlocking {
            val client = OnDeviceChatCompletionsClient(FakeLlm(listOf("All ", "done", "<end_of", "_turn>")))

            val events = client.stream(listOf(ChatMessage(Role.User, "Hi"))).toList()

            val reply = events.filterIsInstance<StreamEvent.Delta>().joinToString("") { it.content }
            assertEquals("All done", reply)
        }

    @Test
    fun thinkingChangesNothingOnDevice() =
        runBlocking {
            // The phone's model has no thinking channel, so the flag must not reach the prompt
            // or the stream: the same turn answers identically either way.
            val plain = FakeLlm(listOf("Done"))
            val thinking = FakeLlm(listOf("Done"))
            val history = listOf(ChatMessage(Role.User, "Hi"))

            val plainEvents = OnDeviceChatCompletionsClient(plain).stream(history, false, null, null, false).toList()
            val thinkingEvents =
                OnDeviceChatCompletionsClient(thinking).stream(history, false, null, null, true).toList()

            assertEquals(plain.prompts, thinking.prompts)
            assertEquals(plainEvents, thinkingEvents)
            assertFalse(thinkingEvents.any { it is StreamEvent.Failed })
        }
}
