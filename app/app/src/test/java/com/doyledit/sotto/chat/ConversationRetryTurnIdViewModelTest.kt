// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import com.doyledit.sotto.projects.StubProjectsClient
import com.doyledit.sotto.session.InMemorySessionStateRepository
import com.doyledit.sotto.transport.StubLinkStatusSource
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.test.setMain
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

/**
 * A retried turn is the same turn (issue #445): every send to the Mac carries a turn id, and
 * Retry resends that id with the original voice flag, so the Mac stores the user message once
 * and replays a reply it already has.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class ConversationRetryTurnIdViewModelTest {
    private val dispatcher = StandardTestDispatcher()

    @Before
    fun setUp() {
        Dispatchers.setMain(dispatcher)
    }

    @After
    fun tearDown() {
        Dispatchers.resetMain()
    }

    /** Records each turn's voice flag, id and binding; the first reply fails, later ones succeed. */
    private class ScriptClient(private val first: List<StreamEvent>) : ChatCompletionsClient {
        val voices = mutableListOf<Boolean>()
        val turnIds = mutableListOf<String?>()
        val bindings = mutableListOf<ChatBinding?>()

        override fun stream(
            messages: List<ChatMessage>,
            voice: Boolean,
            turnId: String?,
            binding: ChatBinding?,
            think: Boolean,
        ): Flow<StreamEvent> {
            voices += voice
            turnIds += turnId
            bindings += binding
            val ok =
                listOf(
                    StreamEvent.RoleStarted,
                    StreamEvent.Delta("Hi."),
                    StreamEvent.Completed("stop"),
                    StreamEvent.Done,
                )
            return flowOf(*(if (turnIds.size == 1) first else ok).toTypedArray())
        }
    }

    private val failed = listOf(StreamEvent.Failed("boom", null))

    private fun viewModel(client: ChatCompletionsClient) =
        ConversationViewModel(
            client = client,
            projectsClient = StubProjectsClient,
            linkStatusSource = StubLinkStatusSource,
            sessionStore = InMemorySessionStateRepository(),
            chatsClient = StubChatsClient,
        )

    private fun ConversationViewModel.say(
        text: String,
        voice: Boolean = false,
        turnId: String? = null,
    ) {
        onIntent(ConversationIntent.InputChanged(text))
        onIntent(ConversationIntent.Send(voice = voice, turnId = turnId))
    }

    @Test
    fun aTypedSendMintsAWellFormedTurnId() =
        runTest(dispatcher) {
            val client = ScriptClient(failed)
            val vm = viewModel(client)
            vm.say("Text Mom")
            advanceUntilIdle()

            val id = client.turnIds.single()
            assertTrue("minted id $id", id != null && TunnelingChatCompletionsClient.TURN_ID_FORMAT.matches(id))
        }

    @Test
    fun retryResendsTheSameTurnIdAndVoiceFlag() =
        runTest(dispatcher) {
            val client = ScriptClient(failed)
            val vm = viewModel(client)
            vm.say("Text Mom", voice = true, turnId = "voice-turn-0001")
            advanceUntilIdle()
            vm.onIntent(ConversationIntent.Retry)
            advanceUntilIdle()

            assertEquals(listOf<String?>("voice-turn-0001", "voice-turn-0001"), client.turnIds)
            assertEquals(listOf(true, true), client.voices)
        }

    @Test
    fun aTypedRetryReusesTheMintedId() =
        runTest(dispatcher) {
            val client = ScriptClient(failed)
            val vm = viewModel(client)
            vm.say("Text Mom")
            advanceUntilIdle()
            vm.onIntent(ConversationIntent.Retry)
            advanceUntilIdle()

            assertEquals(2, client.turnIds.size)
            assertNotNull(client.turnIds[0])
            assertEquals(client.turnIds[0], client.turnIds[1])
            assertEquals(listOf(false, false), client.voices)
        }

    @Test
    fun aNewSendAfterARetryMintsANewId() =
        runTest(dispatcher) {
            val client = ScriptClient(failed)
            val vm = viewModel(client)
            vm.say("Text Mom")
            advanceUntilIdle()
            vm.onIntent(ConversationIntent.Retry)
            advanceUntilIdle()
            vm.say("And Dad")
            advanceUntilIdle()

            assertEquals(3, client.turnIds.size)
            assertNotEquals(client.turnIds[1], client.turnIds[2])
        }

    @Test
    fun aRetryAfterTheChatBindingEchoKeepsTheId() =
        runTest(dispatcher) {
            val echoed = StreamEvent.Routed(projectId = "p-default", chatId = "c-1")
            val client = ScriptClient(listOf(echoed, StreamEvent.Failed("boom", null)))
            val vm = viewModel(client)
            vm.say("Text Mom")
            advanceUntilIdle()
            vm.onIntent(ConversationIntent.Retry)
            advanceUntilIdle()

            assertNotNull(client.turnIds[0])
            assertEquals(client.turnIds[0], client.turnIds[1])
            assertEquals("c-1", client.bindings[1]?.chatId)
        }
}
