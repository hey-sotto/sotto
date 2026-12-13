// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import com.doyledit.sotto.projects.Project
import com.doyledit.sotto.projects.ProjectsClient
import com.doyledit.sotto.projects.StubProjectsClient
import com.doyledit.sotto.session.InMemorySessionStateRepository
import com.doyledit.sotto.session.SessionState
import com.doyledit.sotto.transport.StubLinkStatusSource
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.emptyFlow
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.test.setMain
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Test

/**
 * Unit tests for the session-restore half of [ConversationViewModel] (issue #34): the
 * device-local session, the last selected project and the unsent composer draft, is
 * restored when the ViewModel is constructed after a relaunch, and every change to the
 * selection or the draft is written straight back so the next launch resumes from it.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class ConversationSessionViewModelTest {
    private val dispatcher = StandardTestDispatcher()

    @Before
    fun setUp() {
        Dispatchers.setMain(dispatcher)
    }

    @After
    fun tearDown() {
        Dispatchers.resetMain()
    }

    private val idleChatClient =
        object : ChatCompletionsClient {
            override fun stream(
                messages: List<ChatMessage>,
                voice: Boolean,
                turnId: String?,
                binding: ChatBinding?,
                think: Boolean,
            ): Flow<StreamEvent> = emptyFlow()
        }

    private class FakeProjectsClient(
        private val projectList: List<Project>,
        private val histories: Map<String?, List<ChatMessage>> = emptyMap(),
    ) : ProjectsClient {
        override suspend fun projects(): List<Project> = projectList

        override suspend fun history(projectId: String?): List<ChatMessage> = histories[projectId].orEmpty()
    }

    private val planning = Project(id = "planning", name = "Planning Work")
    private val home = Project(id = "home", name = "Home")

    @Test
    fun restoresSelectedProjectAndDraftOnLaunch() =
        runTest(dispatcher) {
            val session = InMemorySessionStateRepository(SessionState("planning", "the unfinished sentence"))
            val viewModel = ConversationViewModel(idleChatClient, StubProjectsClient, StubLinkStatusSource, session)

            assertEquals("planning", viewModel.state.value.selectedProjectId)
            assertEquals("the unfinished sentence", viewModel.state.value.input)
        }

    @Test
    fun restoredProjectHistoryLoadsOnWorkspaceLoad() =
        runTest(dispatcher) {
            val planningTurns = listOf(ChatMessage(Role.User, "launch?"), ChatMessage(Role.Assistant, "soon"))
            val projects = FakeProjectsClient(listOf(planning, home), mapOf("planning" to planningTurns))
            val session = InMemorySessionStateRepository(SessionState(selectedProjectId = "planning"))
            val viewModel = ConversationViewModel(idleChatClient, projects, StubLinkStatusSource, session)

            viewModel.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()

            assertEquals("planning", viewModel.state.value.selectedProjectId)
            assertEquals(planningTurns, viewModel.state.value.messages)
        }

    @Test
    fun selectingAProjectPersistsIt() =
        runTest(dispatcher) {
            val projects = FakeProjectsClient(listOf(planning, home))
            val session = InMemorySessionStateRepository()
            val viewModel = ConversationViewModel(idleChatClient, projects, StubLinkStatusSource, session)
            viewModel.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()

            viewModel.onIntent(ConversationIntent.SelectProject("planning"))
            advanceUntilIdle()

            assertEquals("planning", session.state.value.selectedProjectId)
        }

    @Test
    fun editingTheDraftPersistsIt() =
        runTest(dispatcher) {
            val session = InMemorySessionStateRepository()
            val viewModel = ConversationViewModel(idleChatClient, StubProjectsClient, StubLinkStatusSource, session)

            viewModel.onIntent(ConversationIntent.InputChanged("draft in progress"))
            advanceUntilIdle()

            assertEquals("draft in progress", session.state.value.draft)
        }

    @Test
    fun sendingClearsThePersistedDraft() =
        runTest(dispatcher) {
            val session = InMemorySessionStateRepository()
            val viewModel = ConversationViewModel(idleChatClient, StubProjectsClient, StubLinkStatusSource, session)

            viewModel.onIntent(ConversationIntent.InputChanged("Say hi"))
            viewModel.onIntent(ConversationIntent.Send())
            advanceUntilIdle()

            assertEquals("", session.state.value.draft)
        }
}
