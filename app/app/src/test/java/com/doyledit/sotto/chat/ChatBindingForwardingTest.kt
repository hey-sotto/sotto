// SPDX-License-Identifier: AGPL-3.0-only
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
        val thinks = mutableListOf<Boolean>()

        override fun stream(
            messages: List<ChatMessage>,
            voice: Boolean,
            turnId: String?,
            binding: ChatBinding?,
            think: Boolean,
        ): Flow<StreamEvent> {
            bindings += binding
            turnIds += turnId
            thinks += think
            return flowOf(*reply.toTypedArray())
        }
    }

    /** An on-device model that is never ready, so the fallback never reroutes. */
    private object NeverReadyLocal : LocalCompletions {
        override fun isReady(): Boolean = false

        override fun stream(
            messages: List<ChatMessage>,
            voice: Boolean,
            turnId: String?,
            binding: ChatBinding?,
            think: Boolean,
        ): Flow<StreamEvent> = error("the local model must not be asked")
    }

    private val reply = listOf(routed, StreamEvent.RoleStarted, StreamEvent.Delta("Done."), StreamEvent.Done)

    private suspend fun forwards(wrap: (ChatCompletionsClient) -> ChatCompletionsClient) {
        val inner = BindingRecorder(reply)

        val events =
            wrap(inner)
                .stream(history, voice = true, turnId = "0b7c6d2e-1f3a", binding = binding, think = true)
                .toList()

        assertEquals(listOf<ChatBinding?>(binding), inner.bindings)
        assertEquals(listOf<String?>("0b7c6d2e-1f3a"), inner.turnIds)
        assertEquals(listOf(true), inner.thinks)
        assertEquals(routed, events.first())
    }

    /** What the recorder behind [wrap] saw for a think flag of each value, in order. */
    private suspend fun thinkSeen(wrap: (ChatCompletionsClient) -> ChatCompletionsClient): List<Boolean> =
        listOf(true, false).map { think ->
            val inner = BindingRecorder(reply)
            wrap(inner).stream(history, voice = false, turnId = null, binding = null, think = think).toList()
            inner.thinks.single()
        }

    @Test
    fun everyDecoratorForwardsTheThinkFlag() =
        runTest {
            assertEquals(
                "alerting forwards think",
                listOf(true, false),
                thinkSeen { AlertingChatCompletionsClient(it, AlertCenter(RecordingNotifier())) },
            )
            assertEquals(
                "unlocking forwards think",
                listOf(true, false),
                thinkSeen { UnlockingChatCompletionsClient(it) { Outcome.Delivered } },
            )
            assertEquals(
                "pairing-aware forwards think",
                listOf(true, false),
                thinkSeen { inner ->
                    PairingAwareChatCompletionsClient(
                        socketPath = "unused",
                        buildDelegate = { _, _, _, _, _ -> inner },
                        macPeer = { null },
                    )
                },
            )
            assertEquals(
                "fallback forwards think",
                listOf(true, false),
                thinkSeen { FallbackChatCompletionsClient(it, NeverReadyLocal) },
            )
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
                        turnId: String?,
                        binding: ChatBinding?,
                        think: Boolean,
                    ): Flow<StreamEvent> {
                        bindings += binding
                        return if (call++ == 0) flowOf(locked) else flowOf(*reply.toTypedArray())
                    }
                }

            UnlockingChatCompletionsClient(inner) { Outcome.Delivered }
                .stream(history, voice = false, turnId = null, binding = binding, think = false)
                .toList()

            assertEquals(listOf<ChatBinding?>(binding, binding), bindings)
        }

    @Test
    fun theUnlockingRetryKeepsTheThinkFlag() =
        runTest {
            val locked = StreamEvent.Failed("locked", TunnelingChatCompletionsClient.ORCHESTRATOR_LOCKED)
            val thinks = mutableListOf<Boolean>()
            val inner =
                object : ChatCompletionsClient {
                    override fun stream(
                        messages: List<ChatMessage>,
                        voice: Boolean,
                        turnId: String?,
                        binding: ChatBinding?,
                        think: Boolean,
                    ): Flow<StreamEvent> {
                        thinks += think
                        return if (thinks.size == 1) flowOf(locked) else flowOf(*reply.toTypedArray())
                    }
                }

            UnlockingChatCompletionsClient(inner) { Outcome.Delivered }
                .stream(history, voice = false, turnId = null, binding = null, think = true)
                .toList()

            assertEquals(listOf(true, true), thinks)
        }

    @Test
    fun aClientWithNoMacBehindItIgnoresTheBinding() =
        runTest {
            // The default overload drops the binding and the turn id and streams as before.
            val events = UnpairedChatCompletionsClient.stream(history, false, null, binding, false).toList()

            assertEquals(UnpairedChatCompletionsClient.NOT_PAIRED, (events.single() as StreamEvent.Failed).code)
        }
}
