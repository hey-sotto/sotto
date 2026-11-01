// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import com.doyledit.sotto.notify.AlertCenter
import com.doyledit.sotto.notify.RecordingNotifier
import com.doyledit.sotto.storekey.Outcome
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * Every decorator between the conversation and the transport forwards the chat binding
 * (issue #444), and passes the Mac's routing echo back up untouched. A decorator that
 * dropped either would quietly start a new chat on every turn again.
 */
class ChatBindingForwardingTest {
    private val binding = ChatBinding(chatId = "c-1", projectId = "p-default")
    private val routed = StreamEvent.Routed(projectId = "p-default", chatId = "c-1")
    private val history = listOf(ChatMessage(Role.User, "Send it to Dad instead"))

    /** Records the binding each call carried and replies with a routed, finished turn. */
    private class BindingRecorder(private val reply: List<StreamEvent>) : ChatCompletionsClient {
        val bindings = mutableListOf<ChatBinding?>()
        val turnIds = mutableListOf<String?>()

        override fun stream(
            messages: List<ChatMessage>,
            voice: Boolean,
        ): Flow<StreamEvent> = stream(messages, voice, null, null)

        override fun stream(
            messages: List<ChatMessage>,
            voice: Boolean,
            turnId: String?,
            binding: ChatBinding?,
        ): Flow<StreamEvent> {
            bindings += binding
            turnIds += turnId
            return flowOf(*reply.toTypedArray())
        }
    }

    /** An on-device model that is never ready, so the fallback never reroutes. */
    private object NeverReadyLocal : LocalCompletions {
        override fun isReady(): Boolean = false

        override fun stream(
            messages: List<ChatMessage>,
            voice: Boolean,
        ): Flow<StreamEvent> = error("the local model must not be asked")
    }

    private val reply = listOf(routed, StreamEvent.RoleStarted, StreamEvent.Delta("Done."), StreamEvent.Done)

    private suspend fun forwards(wrap: (ChatCompletionsClient) -> ChatCompletionsClient) {
        val inner = BindingRecorder(reply)

        val events = wrap(inner).stream(history, voice = true, turnId = "0b7c6d2e-1f3a", binding = binding).toList()

        assertEquals(listOf<ChatBinding?>(binding), inner.bindings)
        assertEquals(listOf<String?>("0b7c6d2e-1f3a"), inner.turnIds)
        assertEquals(routed, events.first())
    }

    @Test
    fun theAlertingDecoratorForwardsTheBinding() =
        runTest { forwards { AlertingChatCompletionsClient(it, AlertCenter(RecordingNotifier())) } }

    @Test
    fun theUnlockingDecoratorForwardsTheBinding() =
        runTest {
            val unlocked = Outcome.Delivered
            forwards { UnlockingChatCompletionsClient(it) { unlocked } }
        }

    @Test
    fun theFallbackDecoratorForwardsTheBinding() =
        runTest {
            val local = NeverReadyLocal
            forwards { FallbackChatCompletionsClient(it, local) }
        }

    @Test
    fun theUnlockingRetryKeepsTheBinding() =
        runTest {
            // A locked Mac refuses before any content; the retry must go to the same chat.
            val locked = StreamEvent.Failed("locked", TunnelingChatCompletionsClient.ORCHESTRATOR_LOCKED)
            var call = 0
            val bindings = mutableListOf<ChatBinding?>()
            val inner =
                object : ChatCompletionsClient {
                    override fun stream(
                        messages: List<ChatMessage>,
                        voice: Boolean,
                    ): Flow<StreamEvent> = error("the binding overload must be used")

                    override fun stream(
                        messages: List<ChatMessage>,
                        voice: Boolean,
                        turnId: String?,
                        binding: ChatBinding?,
                    ): Flow<StreamEvent> {
                        bindings += binding
                        return if (call++ == 0) flowOf(locked) else flowOf(*reply.toTypedArray())
                    }
                }

            UnlockingChatCompletionsClient(inner) { Outcome.Delivered }
                .stream(history, voice = false, turnId = null, binding = binding)
                .toList()

            assertEquals(listOf<ChatBinding?>(binding, binding), bindings)
        }

    @Test
    fun aClientWithNoMacBehindItIgnoresTheBinding() =
        runTest {
            // The default overload drops the binding and the turn id and streams as before.
            val events = UnpairedChatCompletionsClient.stream(history, false, null, binding).toList()

            assertEquals(UnpairedChatCompletionsClient.NOT_PAIRED, (events.single() as StreamEvent.Failed).code)
        }
}
