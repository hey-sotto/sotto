// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import com.doyledit.sotto.transport.MacPeer
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

private const val MAC = "5660d5c84571639dddf3f692262f183f0842ab0c36f246bf1deaecec7d8bf7de"

/**
 * An unpaired phone has no Mac to dial (issue #247: the hardcoded bring-up peer is
 * gone), so the conversation surface must say so instead of silently dialing nothing.
 * These pin the failure envelope and the client selection that produces it.
 */
class UnpairedChatCompletionsClientTest {
    @Test
    fun failsTheTurnWithAPairingPrompt() =
        runBlocking {
            val events = UnpairedChatCompletionsClient.stream(listOf(ChatMessage(Role.User, "hi"))).toList()

            assertEquals(1, events.size)
            val failed = events.single() as StreamEvent.Failed
            assertEquals(NOT_PAIRED, failed.code)
            assertTrue(failed.message.contains("Pair", ignoreCase = true))
        }

    @Test
    fun neverEmitsContentOrCompletion() =
        runBlocking {
            val events =
                UnpairedChatCompletionsClient
                    .stream(listOf(ChatMessage(Role.User, "hi")), voice = true)
                    .toList()

            assertTrue(events.none { it is StreamEvent.Delta })
            assertTrue(events.none { it is StreamEvent.Done })
            assertTrue(events.none { it is StreamEvent.Completed })
        }

    @Test
    fun selectsTheUnpairedClientWhenNoMacIsPaired() {
        assertEquals(
            UnpairedChatCompletionsClient,
            completionsClientFor(macPeer = null, socketPath = SOCKET),
        )
    }

    @Test
    fun selectsTheTunnelingClientOnceAMacIsPaired() {
        val client = completionsClientFor(MacPeer(nodeId = MAC), socketPath = SOCKET)

        assertTrue(client is TunnelingChatCompletionsClient)
    }

    @Test
    fun keepsChatManagementLocalUntilPaired() {
        assertEquals(StubChatsClient, chatsClientFor(macPeer = null, socketPath = SOCKET))
        assertTrue(chatsClientFor(MacPeer(nodeId = MAC), socketPath = SOCKET) is TunnelingChatsClient)
    }

    @Test
    fun picksUpAPairingThatHappensAfterTheClientWasBuilt() {
        // The conversation ViewModel outlives a trip to the pairing screen (chat is the
        // nav start destination), so a client that snapshotted the peer at construction
        // would stay unpaired forever after a successful pairing.
        var paired: MacPeer? = null
        val completions = PairingAwareChatCompletionsClient(SOCKET) { paired }
        val chats = PairingAwareChatsClient(SOCKET) { paired }

        assertEquals(UnpairedChatCompletionsClient, completions.delegate())
        assertEquals(StubChatsClient, chats.delegate())

        paired = MacPeer(nodeId = MAC)

        assertTrue(completions.delegate() is TunnelingChatCompletionsClient)
        assertTrue(chats.delegate() is TunnelingChatsClient)
    }

    @Test
    fun streamsThroughTheUnpairedClientWhileUnpaired() =
        runBlocking {
            val events =
                PairingAwareChatCompletionsClient(SOCKET) { null }
                    .stream(listOf(ChatMessage(Role.User, "hi")))
                    .toList()

            assertEquals(NOT_PAIRED, (events.single() as StreamEvent.Failed).code)
        }

    private companion object {
        val NOT_PAIRED = UnpairedChatCompletionsClient.NOT_PAIRED
        const val SOCKET = "/tmp/sidecar.sock"
    }
}
