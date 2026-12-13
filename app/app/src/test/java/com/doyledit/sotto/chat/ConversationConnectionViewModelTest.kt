// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import com.doyledit.sotto.projects.Project
import com.doyledit.sotto.projects.ProjectsClient
import com.doyledit.sotto.projects.StubProjectsClient
import com.doyledit.sotto.transport.LinkStatus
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
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

/**
 * Unit tests for the connection-handling half of [ConversationViewModel]: the `test:ci`
 * assertions for issue #33. A dropped link surfaces as offline and blocks sending until
 * it returns, and a turn that failed on a lost connection can be retried without
 * retyping.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class ConversationConnectionViewModelTest {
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

    @Test
    fun retryResendsTheLastUserTurnAfterAConnectionLoss() =
        runTest(dispatcher) {
            val client = ScriptedClient()
            val viewModel = ConversationViewModel(client, StubProjectsClient)

            viewModel.onIntent(ConversationIntent.InputChanged("What's the weather?"))
            viewModel.onIntent(ConversationIntent.Send())
            runCurrent()

            // The first stream drops without a [DONE]: the turn fails.
            client.latest().send(StreamEvent.RoleStarted)
            client.latest().close()
            advanceUntilIdle()
            assertNotNull(viewModel.state.value.error)

            viewModel.onIntent(ConversationIntent.Retry)
            runCurrent()

            assertEquals("the failed turn is resent, not a new one", 2, client.calls.size)
            val resent = client.calls.last()
            assertEquals(Role.User, resent.last().role)
            assertEquals("What's the weather?", resent.last().content)
            assertNull("retry clears the prior error", viewModel.state.value.error)
            assertTrue(viewModel.state.value.isStreaming)

            client.latest().send(StreamEvent.Delta("Sunny"))
            client.latest().send(StreamEvent.Completed("stop"))
            client.latest().send(StreamEvent.Done)
            client.latest().close()
            advanceUntilIdle()

            val last = viewModel.state.value.messages.last()
            assertEquals("Sunny", last.content)
            assertFalse(last.isStreaming)
            assertNull(viewModel.state.value.error)
        }

    /** A projects client that fails its first load, then serves an empty workspace. */
    private class FlakyProjectsClient : ProjectsClient {
        var projectCalls = 0

        override suspend fun projects(): List<Project> {
            projectCalls += 1
            if (projectCalls == 1) error("the link is down")
            return emptyList()
        }

        override suspend fun history(projectId: String?): List<ChatMessage> = emptyList()
    }

    @Test
    fun retryAfterAFailedLoadReloadsRatherThanResending() =
        runTest(dispatcher) {
            val client = ScriptedClient()
            val projects = FlakyProjectsClient()
            val viewModel = ConversationViewModel(client, projects)

            viewModel.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()
            assertNotNull(viewModel.state.value.error)

            viewModel.onIntent(ConversationIntent.Retry)
            advanceUntilIdle()

            assertEquals("retry reloads the workspace", 2, projects.projectCalls)
            assertTrue("retry never resends a chat turn after a load failure", client.calls.isEmpty())
            assertNull(viewModel.state.value.error)
        }

    @Test
    fun retryWhileOfflineIsANoOp() =
        runTest(dispatcher) {
            val client = ScriptedClient()
            val link = Channel<LinkStatus>(Channel.UNLIMITED)
            val viewModel = ConversationViewModel(client, StubProjectsClient) { link.receiveAsFlow() }

            viewModel.onIntent(ConversationIntent.InputChanged("Hi"))
            viewModel.onIntent(ConversationIntent.Send())
            runCurrent()
            client.latest().close()
            advanceUntilIdle()
            assertNotNull(viewModel.state.value.error)

            link.send(LinkStatus.Offline)
            advanceUntilIdle()
            viewModel.onIntent(ConversationIntent.Retry)
            runCurrent()

            assertEquals("no resend is attempted while offline", 1, client.calls.size)
        }

    @Test
    fun retryWithoutAFailureIsANoOp() =
        runTest(dispatcher) {
            val client = ScriptedClient()
            val viewModel = ConversationViewModel(client, StubProjectsClient)

            viewModel.onIntent(ConversationIntent.Retry)
            runCurrent()

            assertTrue(client.calls.isEmpty())
        }

    @Test
    fun offlineBlocksSendingAndReconnectRestoresIt() =
        runTest(dispatcher) {
            val client = ScriptedClient()
            val link = Channel<LinkStatus>(Channel.UNLIMITED)
            val viewModel = ConversationViewModel(client, StubProjectsClient) { link.receiveAsFlow() }

            viewModel.onIntent(ConversationIntent.InputChanged("Are you there?"))
            link.send(LinkStatus.Offline)
            advanceUntilIdle()

            assertEquals(LinkStatus.Offline, viewModel.state.value.linkStatus)
            assertFalse(viewModel.state.value.canSend)

            viewModel.onIntent(ConversationIntent.Send())
            runCurrent()
            assertTrue("nothing is sent while offline", client.calls.isEmpty())
            assertEquals("the draft is preserved", "Are you there?", viewModel.state.value.input)

            link.send(LinkStatus.Online)
            advanceUntilIdle()
            assertEquals(LinkStatus.Online, viewModel.state.value.linkStatus)
            assertTrue(viewModel.state.value.canSend)

            viewModel.onIntent(ConversationIntent.Send())
            runCurrent()
            assertEquals(1, client.calls.size)
        }
}
