// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import com.doyledit.sotto.projects.StubProjectsClient
import com.doyledit.sotto.transport.LinkStatus
import com.doyledit.sotto.transport.LinkStatusSource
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
import org.junit.Before
import org.junit.Test

/**
 * The chat plane's reconnect behaviour (issue #291): a turn that dies on the transport
 * asks the link source to re-check, so a Mac that went to sleep becomes a real offline
 * banner rather than a bare error, and the banner's retry drives that same re-check
 * without waiting out the source's backoff.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class ConversationReconnectViewModelTest {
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
        private val channels = mutableListOf<Channel<StreamEvent>>()

        override fun stream(
            messages: List<ChatMessage>,
            voice: Boolean,
            turnId: String?,
            binding: ChatBinding?,
            think: Boolean,
        ): Flow<StreamEvent> {
            val channel = Channel<StreamEvent>(Channel.UNLIMITED)
            channels += channel
            return channel.receiveAsFlow()
        }

        fun latest(): Channel<StreamEvent> = channels.last()
    }

    /** A link source that records every re-check request the conversation asks for. */
    private class RecordingLinkSource(private val link: Channel<LinkStatus>) : LinkStatusSource {
        var rechecks = 0

        override fun status(): Flow<LinkStatus> = link.receiveAsFlow()

        override fun recheck() {
            rechecks++
        }
    }

    @Test
    fun aTurnThatDiesOnTheTransportAsksTheLinkSourceToReCheck() =
        runTest(dispatcher) {
            val client = ScriptedClient()
            val link = RecordingLinkSource(Channel(Channel.UNLIMITED))
            val viewModel = ConversationViewModel(client, StubProjectsClient, link)

            viewModel.onIntent(ConversationIntent.InputChanged("Are you there?"))
            viewModel.onIntent(ConversationIntent.Send())
            runCurrent()
            client.latest().close()
            advanceUntilIdle()

            assertEquals("a dropped turn is exactly when the link may have moved", 1, link.rechecks)
        }

    @Test
    fun aTurnTheTransportCouldNotDeliverAsksTheLinkSourceToReCheck() =
        runTest(dispatcher) {
            val client = ScriptedClient()
            val link = RecordingLinkSource(Channel(Channel.UNLIMITED))
            val viewModel = ConversationViewModel(client, StubProjectsClient, link)

            viewModel.onIntent(ConversationIntent.InputChanged("Hi"))
            viewModel.onIntent(ConversationIntent.Send())
            runCurrent()
            client.latest().send(
                StreamEvent.Failed("no route", TunnelingChatCompletionsClient.MAC_UNREACHABLE),
            )
            client.latest().close()
            advanceUntilIdle()

            assertEquals(1, link.rechecks)
        }

    @Test
    fun aTurnThePhoneAnsweredItselfAsksTheLinkSourceToReCheck() =
        runTest(dispatcher) {
            val client = ScriptedClient()
            val link = RecordingLinkSource(Channel(Channel.UNLIMITED))
            val viewModel = ConversationViewModel(client, StubProjectsClient, link)

            viewModel.onIntent(ConversationIntent.InputChanged("Hi"))
            viewModel.onIntent(ConversationIntent.Send())
            runCurrent()
            // The edge fallback only fires when the Mac produced nothing, so it is itself
            // evidence the link moved; without this the banner would never catch up.
            client.latest().send(StreamEvent.ServedLocally)
            client.latest().send(StreamEvent.Delta("On-device answer"))
            client.latest().send(StreamEvent.Done)
            client.latest().close()
            advanceUntilIdle()

            assertEquals(1, link.rechecks)
        }

    @Test
    fun aRefusalTheMacItselfSentDoesNotDisturbTheLink() =
        runTest(dispatcher) {
            val client = ScriptedClient()
            val link = RecordingLinkSource(Channel(Channel.UNLIMITED))
            val viewModel = ConversationViewModel(client, StubProjectsClient, link)

            viewModel.onIntent(ConversationIntent.InputChanged("Hi"))
            viewModel.onIntent(ConversationIntent.Send())
            runCurrent()
            client.latest().send(
                StreamEvent.Failed("the server returned HTTP 500", TunnelingChatCompletionsClient.MAC_HTTP_ERROR),
            )
            client.latest().close()
            advanceUntilIdle()

            assertEquals("a Mac that answered proves the link is up", 0, link.rechecks)
        }

    @Test
    fun aCleanTurnDoesNotDisturbTheLink() =
        runTest(dispatcher) {
            val client = ScriptedClient()
            val link = RecordingLinkSource(Channel(Channel.UNLIMITED))
            val viewModel = ConversationViewModel(client, StubProjectsClient, link)

            viewModel.onIntent(ConversationIntent.InputChanged("Hi"))
            viewModel.onIntent(ConversationIntent.Send())
            runCurrent()
            client.latest().send(StreamEvent.Delta("Hello"))
            client.latest().send(StreamEvent.Done)
            client.latest().close()
            advanceUntilIdle()

            assertEquals("a turn that completed says nothing new about the link", 0, link.rechecks)
        }

    @Test
    fun theReconnectIntentDrivesAnImmediateReCheck() =
        runTest(dispatcher) {
            val channel = Channel<LinkStatus>(Channel.UNLIMITED)
            val link = RecordingLinkSource(channel)
            val viewModel = ConversationViewModel(ScriptedClient(), StubProjectsClient, link)

            channel.send(LinkStatus.Offline)
            advanceUntilIdle()
            viewModel.onIntent(ConversationIntent.Reconnect)
            runCurrent()

            assertEquals(1, link.rechecks)
            assertEquals(
                "asking to re-check does not itself claim the link is back",
                LinkStatus.Offline,
                viewModel.state.value.linkStatus,
            )
        }

    @Test
    fun reconnectingWhileOnlineIsHarmless() =
        runTest(dispatcher) {
            val channel = Channel<LinkStatus>(Channel.UNLIMITED)
            val link = RecordingLinkSource(channel)
            val viewModel = ConversationViewModel(ScriptedClient(), StubProjectsClient, link)

            channel.send(LinkStatus.Online)
            advanceUntilIdle()
            viewModel.onIntent(ConversationIntent.Reconnect)
            runCurrent()

            assertEquals(1, link.rechecks)
            assertEquals(LinkStatus.Online, viewModel.state.value.linkStatus)
        }
}
