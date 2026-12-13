// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import com.doyledit.sotto.projects.StubProjectsClient
import com.doyledit.sotto.session.InMemorySessionStateRepository
import com.doyledit.sotto.transport.LinkStatus
import com.doyledit.sotto.transport.LinkStatusSource
import com.doyledit.sotto.transport.StubLinkStatusSource
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.Flow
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
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

/**
 * The conversation half of the off-network fallback (issue #290). Offline gating exists
 * because a turn the Mac cannot answer is a dead turn; once the phone can answer it
 * itself, the composer must stay live and the transcript must say who answered.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class ConversationEdgeFallbackViewModelTest {
    private val dispatcher = StandardTestDispatcher()

    @Before
    fun setUp() {
        Dispatchers.setMain(dispatcher)
    }

    @After
    fun tearDown() {
        Dispatchers.resetMain()
    }

    /** A completions client that hands each call its own controllable event channel. */
    private class ScriptedClient : ChatCompletionsClient {
        val calls = mutableListOf<List<ChatMessage>>()
        private val channels = mutableListOf<Channel<StreamEvent>>()

        override fun stream(
            messages: List<ChatMessage>,
            voice: Boolean,
            turnId: String?,
            binding: ChatBinding?,
            think: Boolean,
        ): Flow<StreamEvent> {
            calls += messages
            val channel = Channel<StreamEvent>(Channel.UNLIMITED)
            channels += channel
            return channel.receiveAsFlow()
        }

        fun latest(): Channel<StreamEvent> = channels.last()
    }

    /** A ViewModel whose phone carries a usable edge model. */
    private fun edgeViewModel(
        client: ChatCompletionsClient,
        linkStatusSource: LinkStatusSource = StubLinkStatusSource,
    ) = ConversationViewModel(
        client = client,
        projectsClient = StubProjectsClient,
        linkStatusSource = linkStatusSource,
        sessionStore = InMemorySessionStateRepository(),
        edgeReady = { true },
    )

    @Test
    fun offlineStillSendsWhenTheEdgeModelCanAnswer() =
        runTest(dispatcher) {
            val client = ScriptedClient()
            val link = Channel<LinkStatus>(Channel.UNLIMITED)
            val viewModel =
                edgeViewModel(client) { link.receiveAsFlow() }

            viewModel.onIntent(ConversationIntent.InputChanged("Are you there?"))
            link.send(LinkStatus.Offline)
            advanceUntilIdle()

            assertTrue(viewModel.state.value.edgeFallbackReady)
            assertTrue("the on-device model can serve this turn", viewModel.state.value.canSend)

            viewModel.onIntent(ConversationIntent.Send())
            runCurrent()

            assertEquals(1, client.calls.size)
        }

    @Test
    fun offlineKeepsBlockingSendingWithoutAnEdgeModel() =
        runTest(dispatcher) {
            val client = ScriptedClient()
            val link = Channel<LinkStatus>(Channel.UNLIMITED)
            val viewModel = ConversationViewModel(client, StubProjectsClient) { link.receiveAsFlow() }

            viewModel.onIntent(ConversationIntent.InputChanged("Are you there?"))
            link.send(LinkStatus.Offline)
            advanceUntilIdle()

            assertFalse(viewModel.state.value.edgeFallbackReady)
            assertFalse(viewModel.state.value.canSend)
        }

    @Test
    fun retryWhileOfflineIsAllowedOnceTheEdgeModelCanAnswer() =
        runTest(dispatcher) {
            val client = ScriptedClient()
            val link = Channel<LinkStatus>(Channel.UNLIMITED)
            val viewModel =
                edgeViewModel(client) { link.receiveAsFlow() }

            viewModel.onIntent(ConversationIntent.InputChanged("Hi"))
            viewModel.onIntent(ConversationIntent.Send())
            runCurrent()
            client.latest().close()
            advanceUntilIdle()

            link.send(LinkStatus.Offline)
            advanceUntilIdle()
            viewModel.onIntent(ConversationIntent.Retry)
            runCurrent()

            assertEquals("the failed turn is resent to the on-device model", 2, client.calls.size)
        }

    @Test
    fun rereadsEdgeReadinessWhenTheWorkspaceLoads() =
        runTest(dispatcher) {
            // The bundle can be installed while the app is alive, and the shipped link source
            // emits once, so construction alone is not enough to notice.
            var installed = false
            val viewModel =
                ConversationViewModel(
                    client = ScriptedClient(),
                    projectsClient = StubProjectsClient,
                    linkStatusSource = StubLinkStatusSource,
                    sessionStore = InMemorySessionStateRepository(),
                    edgeReady = { installed },
                )
            advanceUntilIdle()
            assertFalse(viewModel.state.value.edgeFallbackReady)

            installed = true
            viewModel.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()

            assertTrue(viewModel.state.value.edgeFallbackReady)
        }

    @Test
    fun marksTheTurnTheEdgeModelAnswered() =
        runTest(dispatcher) {
            val client = ScriptedClient()
            val viewModel = edgeViewModel(client)

            viewModel.onIntent(ConversationIntent.InputChanged("Hi"))
            viewModel.onIntent(ConversationIntent.Send())
            runCurrent()
            client.latest().send(StreamEvent.ServedLocally)
            client.latest().send(StreamEvent.Delta("Half past two."))
            client.latest().send(StreamEvent.Done)
            client.latest().close()
            advanceUntilIdle()

            val reply = viewModel.state.value.messages.last()
            assertEquals("Half past two.", reply.content)
            assertTrue("the transcript must not pass a local reply off as the Mac's", reply.servedOnDevice)
            assertFalse(viewModel.state.value.messages.first().servedOnDevice)
            assertEquals(listOf(ActivityItem.OFFLINE_SERVED_LABEL), reply.activity.map { it.label })
        }

    @Test
    fun aMacAnsweredTurnIsNeverMarkedOnDevice() =
        runTest(dispatcher) {
            val client = ScriptedClient()
            val viewModel = edgeViewModel(client)

            viewModel.onIntent(ConversationIntent.InputChanged("Hi"))
            viewModel.onIntent(ConversationIntent.Send())
            runCurrent()
            client.latest().send(StreamEvent.Delta("Hello"))
            client.latest().send(StreamEvent.Done)
            client.latest().close()
            advanceUntilIdle()

            assertFalse(viewModel.state.value.messages.last().servedOnDevice)
        }
}
