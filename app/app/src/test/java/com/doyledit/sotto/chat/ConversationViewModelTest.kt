// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import com.doyledit.sotto.projects.StubProjectsClient
import com.doyledit.sotto.session.InMemorySessionStateRepository
import com.doyledit.sotto.transport.LinkStatus
import com.doyledit.sotto.transport.StubLinkStatusSource
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.emptyFlow
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.flow.receiveAsFlow
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.test.setMain
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

/**
 * Unit tests for [ConversationViewModel], driven with a fake orchestrator that emits
 * the docs/specs/api.md section 8 stream. These are the `test:ci` assertions called
 * out in docs/specs/testing.md: sending issues the correct request, content deltas
 * are appended incrementally (not only at end of stream), and the terminal chunk plus
 * `[DONE]` close the turn.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class ConversationViewModelTest {
    private val dispatcher = StandardTestDispatcher()

    @Before
    fun setUp() {
        Dispatchers.setMain(dispatcher)
    }

    @After
    fun tearDown() {
        Dispatchers.resetMain()
    }

    private class FakeClient : ChatCompletionsClient {
        var captured: List<ChatMessage>? = null
        val events = Channel<StreamEvent>(Channel.UNLIMITED)

        var capturedVoice: Boolean = false

        override fun stream(
            messages: List<ChatMessage>,
            voice: Boolean,
            turnId: String?,
            binding: ChatBinding?,
            think: Boolean,
        ): Flow<StreamEvent> {
            captured = messages
            capturedVoice = voice
            return events.receiveAsFlow()
        }
    }

    @Test
    fun sendIssuesRequestAndStreamsTokensIncrementally() =
        runTest(dispatcher) {
            val fake = FakeClient()
            val viewModel = ConversationViewModel(fake, StubProjectsClient)

            viewModel.onIntent(ConversationIntent.InputChanged("Say hello in three words."))
            viewModel.onIntent(ConversationIntent.Send())
            runCurrent()

            assertEquals(Role.User, fake.captured?.last()?.role)
            assertEquals("Say hello in three words.", fake.captured?.last()?.content)
            assertTrue(viewModel.state.value.isStreaming)
            assertEquals("", viewModel.state.value.input)

            fake.events.send(StreamEvent.RoleStarted)
            fake.events.send(StreamEvent.Delta("Hello"))
            runCurrent()
            assertEquals("Hello", viewModel.state.value.messages.last().content)

            fake.events.send(StreamEvent.Delta(" there"))
            runCurrent()
            assertEquals("Hello there", viewModel.state.value.messages.last().content)

            fake.events.send(StreamEvent.Delta(" friend"))
            fake.events.send(StreamEvent.Completed("stop"))
            fake.events.send(StreamEvent.Done)
            fake.events.close()
            advanceUntilIdle()

            val last = viewModel.state.value.messages.last()
            assertEquals("Hello there friend", last.content)
            assertFalse(last.isStreaming)
            assertFalse(viewModel.state.value.isStreaming)
            assertNull(viewModel.state.value.error)
        }

    @Test
    fun aServedByEventIsReported() =
        runTest(dispatcher) {
            val fake = FakeClient()
            val reported = mutableListOf<String>()
            val viewModel =
                ConversationViewModel(
                    client = fake,
                    projectsClient = StubProjectsClient,
                    linkStatusSource = StubLinkStatusSource,
                    sessionStore = InMemorySessionStateRepository(),
                    servedModels = { reported += it },
                )
            viewModel.onIntent(ConversationIntent.InputChanged("Hi"))
            viewModel.onIntent(ConversationIntent.Send())
            runCurrent()

            fake.events.send(StreamEvent.ServedBy("gemma4:31b-mlx"))
            fake.events.send(StreamEvent.RoleStarted)
            fake.events.send(StreamEvent.Delta("Hello"))
            fake.events.send(StreamEvent.Done)
            fake.events.close()
            advanceUntilIdle()

            assertEquals(listOf("gemma4:31b-mlx"), reported)
            assertEquals("Hello", viewModel.state.value.messages.last().content)
            assertNull(viewModel.state.value.error)
        }

    @Test
    fun streamThatEndsWithoutDoneFailsTheTurn() =
        runTest(dispatcher) {
            val fake = FakeClient()
            val viewModel = ConversationViewModel(fake, StubProjectsClient)
            viewModel.onIntent(ConversationIntent.InputChanged("Hi"))
            viewModel.onIntent(ConversationIntent.Send())
            runCurrent()

            fake.events.send(StreamEvent.RoleStarted)
            fake.events.send(StreamEvent.Delta("Let me check"))
            fake.events.close()
            advanceUntilIdle()

            assertFalse(viewModel.state.value.isStreaming)
            assertEquals("Let me check", viewModel.state.value.messages.last().content)
            assertNotNull(viewModel.state.value.error)
        }

    @Test
    fun midStreamErrorSetsErrorAndKeepsPartialContent() =
        runTest(dispatcher) {
            val fake = FakeClient()
            val viewModel = ConversationViewModel(fake, StubProjectsClient)
            viewModel.onIntent(ConversationIntent.InputChanged("Hi"))
            viewModel.onIntent(ConversationIntent.Send())
            runCurrent()

            val error = StreamEvent.Failed("model backend disconnected", "backend_down")
            fake.events.send(StreamEvent.RoleStarted)
            fake.events.send(StreamEvent.Delta("Let me check"))
            fake.events.send(error)
            fake.events.close()
            advanceUntilIdle()

            assertFalse(viewModel.state.value.isStreaming)
            assertEquals("Let me check", viewModel.state.value.messages.last().content)
            assertEquals("model backend disconnected", viewModel.state.value.error)
        }

    @Test
    fun blankInputDoesNotSend() =
        runTest(dispatcher) {
            val fake = FakeClient()
            val viewModel = ConversationViewModel(fake, StubProjectsClient)
            viewModel.onIntent(ConversationIntent.InputChanged("   "))
            viewModel.onIntent(ConversationIntent.Send())
            runCurrent()

            assertTrue(viewModel.state.value.messages.isEmpty())
            assertNull(fake.captured)
        }

    /** Records the turn id each send handed the client, through the turn-aware overload. */
    private class TurnRecordingClient : ChatCompletionsClient {
        val turnIds = mutableListOf<String?>()
        val thinks = mutableListOf<Boolean>()

        override fun stream(
            messages: List<ChatMessage>,
            voice: Boolean,
            turnId: String?,
            binding: ChatBinding?,
            think: Boolean,
        ): Flow<StreamEvent> {
            turnIds += turnId
            thinks += think
            return emptyFlow()
        }
    }

    @Test
    fun viewModelPassesThinkFalseForVoiceSends() =
        runTest(dispatcher) {
            // Thinking is a typed-only toggle (Task 16 adds it); a spoken send never asks for it.
            val fake = TurnRecordingClient()
            val viewModel = ConversationViewModel(fake, StubProjectsClient)

            viewModel.onIntent(ConversationIntent.InputChanged("Text Mom that I'm on my way home"))
            viewModel.onIntent(ConversationIntent.Send(voice = true, turnId = "0b7c6d2e-1f3a-4c5b-9d8e-7f6a5b4c3d2e"))
            advanceUntilIdle()

            assertEquals(listOf(false), fake.thinks)
        }

    @Test
    fun viewModelPassesThinkFalseForTypedSends() =
        runTest(dispatcher) {
            // Pins the default until Task 16 adds the typed toggle.
            val fake = TurnRecordingClient()
            val viewModel = ConversationViewModel(fake, StubProjectsClient)

            viewModel.onIntent(ConversationIntent.InputChanged("What's the weather?"))
            viewModel.onIntent(ConversationIntent.Send())
            advanceUntilIdle()

            assertEquals(listOf(false), fake.thinks)
        }

    @Test
    fun toggleThinkFlipsTheFlag() =
        runTest(dispatcher) {
            val viewModel = ConversationViewModel(TurnRecordingClient(), StubProjectsClient)
            assertFalse(viewModel.state.value.thinkNext)

            viewModel.onIntent(ConversationIntent.ToggleThink)
            assertTrue(viewModel.state.value.thinkNext)

            viewModel.onIntent(ConversationIntent.ToggleThink)
            assertFalse(viewModel.state.value.thinkNext)
        }

    @Test
    fun typedSendPassesThinkAndResetsIt() =
        runTest(dispatcher) {
            val fake = TurnRecordingClient()
            val viewModel = ConversationViewModel(fake, StubProjectsClient)

            viewModel.onIntent(ConversationIntent.ToggleThink)
            viewModel.onIntent(ConversationIntent.InputChanged("Plan my week"))
            viewModel.onIntent(ConversationIntent.Send())
            advanceUntilIdle()
            assertFalse(viewModel.state.value.thinkNext)

            viewModel.onIntent(ConversationIntent.InputChanged("And Friday?"))
            viewModel.onIntent(ConversationIntent.Send())
            advanceUntilIdle()

            assertEquals(listOf(true, false), fake.thinks)
        }

    @Test
    fun voiceSendNeverPassesThink() =
        runTest(dispatcher) {
            val fake = TurnRecordingClient()
            val viewModel = ConversationViewModel(fake, StubProjectsClient)

            viewModel.onIntent(ConversationIntent.ToggleThink)
            viewModel.onIntent(ConversationIntent.InputChanged("Set a timer"))
            viewModel.onIntent(ConversationIntent.Send(voice = true, turnId = "0b7c6d2e-1f3a-4c5b-9d8e-7f6a5b4c3d2e"))
            advanceUntilIdle()

            assertEquals(listOf(false), fake.thinks)
            assertFalse(viewModel.state.value.thinkNext)
        }

    @Test
    fun toggleIsIgnoredWhileOffline() =
        runTest(dispatcher) {
            val link = Channel<LinkStatus>(Channel.UNLIMITED)
            val viewModel = ConversationViewModel(TurnRecordingClient(), StubProjectsClient) { link.receiveAsFlow() }
            link.send(LinkStatus.Offline)
            advanceUntilIdle()

            viewModel.onIntent(ConversationIntent.ToggleThink)

            assertFalse(viewModel.state.value.thinkNext)
            assertFalse(viewModel.state.value.canThink)
        }

    @Test
    fun goingOfflineClearsTheToggle() =
        runTest(dispatcher) {
            val link = Channel<LinkStatus>(Channel.UNLIMITED)
            val viewModel = ConversationViewModel(TurnRecordingClient(), StubProjectsClient) { link.receiveAsFlow() }
            link.send(LinkStatus.Online)
            advanceUntilIdle()
            viewModel.onIntent(ConversationIntent.ToggleThink)
            assertTrue(viewModel.state.value.thinkNext)

            link.send(LinkStatus.Offline)
            advanceUntilIdle()

            assertFalse(viewModel.state.value.thinkNext)
        }

    @Test
    fun thinkOffByDefaultOnANewConversation() =
        runTest(dispatcher) {
            val viewModel = ConversationViewModel(TurnRecordingClient(), StubProjectsClient)
            assertFalse(viewModel.state.value.thinkNext)

            viewModel.onIntent(ConversationIntent.ToggleThink)
            viewModel.onIntent(ConversationIntent.NewChat)
            advanceUntilIdle()

            assertFalse(viewModel.state.value.thinkNext)
        }

    @Test
    fun openingAnExistingChatClearsTheToggle() =
        runTest(dispatcher) {
            val viewModel = ConversationViewModel(TurnRecordingClient(), StubProjectsClient)

            viewModel.onIntent(ConversationIntent.ToggleThink)
            assertTrue(viewModel.state.value.thinkNext)
            viewModel.onIntent(ConversationIntent.SelectChat("c1"))
            advanceUntilIdle()

            assertFalse(viewModel.state.value.thinkNext)
        }

    @Test
    fun retryReusesTheFailedTurnsThinkValue() =
        runTest(dispatcher) {
            val thinks = mutableListOf<Boolean>()
            val client =
                object : ChatCompletionsClient {
                    override fun stream(
                        messages: List<ChatMessage>,
                        voice: Boolean,
                        turnId: String?,
                        binding: ChatBinding?,
                        think: Boolean,
                    ): Flow<StreamEvent> {
                        thinks += think
                        return flowOf(StreamEvent.Failed("model backend disconnected", "backend_down"))
                    }
                }
            val viewModel = ConversationViewModel(client, StubProjectsClient)

            viewModel.onIntent(ConversationIntent.ToggleThink)
            viewModel.onIntent(ConversationIntent.InputChanged("Why is the sky blue?"))
            viewModel.onIntent(ConversationIntent.Send())
            advanceUntilIdle()
            viewModel.onIntent(ConversationIntent.Retry)
            advanceUntilIdle()

            assertEquals(listOf(true, true), thinks)
        }

    @Test
    fun aVoiceSendKeepsItsTurnIdAndATypedSendMintsItsOwn() =
        runTest(dispatcher) {
            val fake = TurnRecordingClient()
            val viewModel = ConversationViewModel(fake, StubProjectsClient)

            viewModel.onIntent(ConversationIntent.InputChanged("Text Mom that I'm on my way home"))
            viewModel.onIntent(ConversationIntent.Send(voice = true, turnId = "0b7c6d2e-1f3a-4c5b-9d8e-7f6a5b4c3d2e"))
            advanceUntilIdle()
            viewModel.onIntent(ConversationIntent.InputChanged("What's the weather?"))
            viewModel.onIntent(ConversationIntent.Send())
            advanceUntilIdle()

            assertEquals("0b7c6d2e-1f3a-4c5b-9d8e-7f6a5b4c3d2e", fake.turnIds[0])
            val typed = fake.turnIds[1]
            assertTrue(typed != null && TunnelingChatCompletionsClient.TURN_ID_FORMAT.matches(typed))
        }
}
