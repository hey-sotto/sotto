// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import com.doyledit.sotto.projects.Project
import com.doyledit.sotto.projects.ProjectsClient
import com.doyledit.sotto.transport.LinkStatus
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.mapNotNull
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
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

/**
 * The Phase 2 golden path (docs/specs/testing.md section 8): the cohesive `test:ci`
 * slice that proves the chatbot app is real end to end, with no live Mac and no real
 * transport.
 *
 * The whole flow runs against one hermetic [FakeOrchestrator] standing in for the Mac
 * reached over the sidecar: it serves the project list and per-project history like the
 * REST surface (docs/specs/data-and-rest.md) and streams a completion as the raw
 * Server-Sent Events of docs/specs/api.md section 6, decoded through the production
 * [ChatStreamParser]. So the test exercises the real wire format from bytes to rendered
 * [ConversationUiState], not a hand-built event list.
 *
 * The two legs together are the golden path: select a project and watch a reply render
 * token by token, then lose the link mid-session and recover. The full real-world slice
 * (a person on a real phone watching Compose render over iroh) stays `test:manual`.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class GoldenPathPhase2Test {
    private val dispatcher = StandardTestDispatcher()

    @Before
    fun setUp() {
        Dispatchers.setMain(dispatcher)
    }

    @After
    fun tearDown() {
        Dispatchers.resetMain()
    }

    private val planning = Project(id = "planning", name = "Planning Work")
    private val home = Project(id = "home", name = "Home")
    private val planningHistory =
        listOf(
            ChatMessage(Role.User, "What's left before the launch?"),
            ChatMessage(Role.Assistant, "Copy review and final QA."),
        )

    @Test
    fun goldenPathSelectsAProjectSendsAndRendersTheStreamedReplyIncrementally() =
        runTest(dispatcher) {
            val orchestrator =
                FakeOrchestrator(listOf(planning, home), mapOf("planning" to planningHistory))
            val viewModel = ConversationViewModel(orchestrator, orchestrator)

            // Selecting a project loads its history as the visible transcript.
            viewModel.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()
            assertEquals(listOf(planning, home), viewModel.state.value.projects)
            viewModel.onIntent(ConversationIntent.SelectProject("planning"))
            advanceUntilIdle()
            assertEquals(planningHistory, viewModel.state.value.messages)

            // Sending issues the request with the full history plus the new user turn.
            viewModel.onIntent(ConversationIntent.InputChanged("What's the capital of France?"))
            viewModel.onIntent(ConversationIntent.Send())
            runCurrent()
            assertEquals(
                planningHistory + ChatMessage(Role.User, "What's the capital of France?"),
                orchestrator.sentTurns.single(),
            )
            assertEquals("the draft is cleared once sent", "", viewModel.state.value.input)

            // Tokens render as they arrive, not only at end of stream.
            orchestrator.push(ROLE_CHUNK)
            advanceUntilIdle()
            assertEquals("", streamingReply(viewModel).content)
            orchestrator.push(contentChunk("Paris"))
            advanceUntilIdle()
            assertEquals("Paris", streamingReply(viewModel).content)
            assertTrue("the reply is still streaming", streamingReply(viewModel).isStreaming)
            orchestrator.push(contentChunk("."))
            advanceUntilIdle()
            assertEquals("Paris.", streamingReply(viewModel).content)

            // finish_reason: stop then the [DONE] sentinel close the turn.
            orchestrator.push(STOP_CHUNK)
            orchestrator.push(DONE_SENTINEL)
            orchestrator.close()
            advanceUntilIdle()
            val reply = viewModel.state.value.messages.last()
            assertEquals("Paris.", reply.content)
            assertEquals(Role.Assistant, reply.role)
            assertFalse("the turn is finalized", reply.isStreaming)
            assertFalse(viewModel.state.value.isStreaming)
            assertNull(viewModel.state.value.error)
        }

    @Test
    fun goldenPathHoldsAMessageWhileOfflineThenSendsItOnRecovery() =
        runTest(dispatcher) {
            val orchestrator = FakeOrchestrator(listOf(home), emptyMap())
            val link = Channel<LinkStatus>(Channel.UNLIMITED)
            val viewModel = ConversationViewModel(orchestrator, orchestrator) { link.receiveAsFlow() }

            // The link drops: composing is allowed but sending is refused.
            link.send(LinkStatus.Offline)
            advanceUntilIdle()
            viewModel.onIntent(ConversationIntent.InputChanged("Are you there?"))
            viewModel.onIntent(ConversationIntent.Send())
            runCurrent()
            assertTrue("nothing is sent while offline", orchestrator.sentTurns.isEmpty())
            assertEquals("the draft is held", "Are you there?", viewModel.state.value.input)
            assertFalse(viewModel.state.value.canSend)

            // The link returns: the held message now sends and streams to completion.
            link.send(LinkStatus.Online)
            advanceUntilIdle()
            assertTrue(viewModel.state.value.canSend)
            viewModel.onIntent(ConversationIntent.Send())
            runCurrent()
            assertEquals(
                listOf(ChatMessage(Role.User, "Are you there?")),
                orchestrator.sentTurns.single(),
            )
            orchestrator.push(ROLE_CHUNK)
            orchestrator.push(contentChunk("I'm here."))
            orchestrator.push(STOP_CHUNK)
            orchestrator.push(DONE_SENTINEL)
            orchestrator.close()
            advanceUntilIdle()
            val reply = viewModel.state.value.messages.last()
            assertEquals("I'm here.", reply.content)
            assertFalse(reply.isStreaming)
            assertNull(viewModel.state.value.error)
        }

    /** The in-flight streaming assistant turn: always the last message once a send starts. */
    private fun streamingReply(viewModel: ConversationViewModel): ChatMessage = viewModel.state.value.messages.last()

    /**
     * One hermetic stand-in for the Mac orchestrator behind the sidecar. It answers the
     * projects and history reads and, for each completion, hands back a flow fed by a raw
     * SSE line channel decoded through the production [ChatStreamParser], so a test can
     * frame the wire bytes exactly as the server would and step them one at a time.
     */
    private class FakeOrchestrator(
        private val projectList: List<Project>,
        private val histories: Map<String?, List<ChatMessage>>,
    ) : ChatCompletionsClient, ProjectsClient {
        val sentTurns = mutableListOf<List<ChatMessage>>()
        private val streams = mutableListOf<Channel<String>>()

        override fun stream(
            messages: List<ChatMessage>,
            voice: Boolean,
            turnId: String?,
            binding: ChatBinding?,
            think: Boolean,
        ): Flow<StreamEvent> {
            sentTurns += messages
            val lines = Channel<String>(Channel.UNLIMITED)
            streams += lines
            return lines.receiveAsFlow().mapNotNull(ChatStreamParser::parseLine)
        }

        /** Frames one raw SSE line onto the in-flight stream, as the orchestrator would. */
        suspend fun push(line: String) = streams.last().send(line)

        /** Closes the stream, as a clean socket close after the `[DONE]` sentinel would. */
        fun close() {
            streams.last().close()
        }

        override suspend fun projects(): List<Project> = projectList

        override suspend fun history(projectId: String?): List<ChatMessage> = histories[projectId].orEmpty()
    }

    private companion object {
        private const val CHUNK_HEAD =
            """data: {"id":"chatcmpl-golden","object":"chat.completion.chunk",""" +
                """"created":1782950400,"model":"sotto-gemma4-26b","""
        const val ROLE_CHUNK =
            CHUNK_HEAD + """"choices":[{"index":0,"delta":{"role":"assistant"},"finish_reason":null}]}"""
        const val STOP_CHUNK =
            CHUNK_HEAD + """"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}"""
        const val DONE_SENTINEL = "data: [DONE]"

        fun contentChunk(text: String): String =
            CHUNK_HEAD + """"choices":[{"index":0,"delta":{"content":"$text"},"finish_reason":null}]}"""
    }
}
