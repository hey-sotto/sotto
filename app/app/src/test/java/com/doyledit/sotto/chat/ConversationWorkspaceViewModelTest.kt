// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import com.doyledit.sotto.projects.Project
import com.doyledit.sotto.projects.ProjectsClient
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
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Before
import org.junit.Test

/**
 * Unit tests for the project-selection half of [ConversationViewModel], driven with a
 * fake [ProjectsClient] and an idle completions client. These are the `test:ci`
 * assertions for issue #31: the workspace loads on demand, selecting a project makes
 * that project's history the visible transcript, a cached transcript is reused without
 * a second fetch, and a failed load surfaces an error instead of throwing.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class ConversationWorkspaceViewModelTest {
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
        val historyCalls = mutableListOf<String?>()
        var failProjects = false

        override suspend fun projects(): List<Project> {
            if (failProjects) error("the link is down")
            return projectList
        }

        override suspend fun history(projectId: String?): List<ChatMessage> {
            historyCalls += projectId
            return histories[projectId].orEmpty()
        }
    }

    private val planning = Project(id = "planning", name = "Planning Work")
    private val home = Project(id = "home", name = "Home")

    @Test
    fun loadWorkspaceLoadsProjectsAndRecentHistory() =
        runTest(dispatcher) {
            val recent = listOf(ChatMessage(Role.User, "quick one"))
            val projects = FakeProjectsClient(listOf(planning, home), mapOf(null to recent))
            val viewModel = ConversationViewModel(idleChatClient, projects)

            viewModel.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()

            assertEquals(listOf(planning, home), viewModel.state.value.projects)
            assertNull(viewModel.state.value.selectedProjectId)
            assertEquals(recent, viewModel.state.value.messages)
        }

    @Test
    fun selectingAProjectMakesItsHistoryTheTranscript() =
        runTest(dispatcher) {
            val planningTurns = listOf(ChatMessage(Role.User, "launch?"), ChatMessage(Role.Assistant, "soon"))
            val projects = FakeProjectsClient(listOf(planning, home), mapOf("planning" to planningTurns))
            val viewModel = ConversationViewModel(idleChatClient, projects)
            viewModel.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()

            viewModel.onIntent(ConversationIntent.SelectProject("planning"))
            advanceUntilIdle()

            assertEquals("planning", viewModel.state.value.selectedProjectId)
            assertEquals(planningTurns, viewModel.state.value.messages)
        }

    @Test
    fun switchingBackToACachedProjectRestoresItsTranscriptWithoutRefetching() =
        runTest(dispatcher) {
            val recent = listOf(ChatMessage(Role.User, "recent"))
            val planningTurns = listOf(ChatMessage(Role.User, "planning"))
            val projects =
                FakeProjectsClient(listOf(planning), mapOf(null to recent, "planning" to planningTurns))
            val viewModel = ConversationViewModel(idleChatClient, projects)
            viewModel.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()

            viewModel.onIntent(ConversationIntent.SelectProject("planning"))
            advanceUntilIdle()
            viewModel.onIntent(ConversationIntent.SelectProject(null))
            advanceUntilIdle()
            viewModel.onIntent(ConversationIntent.SelectProject("planning"))
            advanceUntilIdle()

            assertEquals(planningTurns, viewModel.state.value.messages)
            assertEquals(1, projects.historyCalls.count { it == "planning" })
        }

    @Test
    fun failedWorkspaceLoadSurfacesAnError() =
        runTest(dispatcher) {
            val projects = FakeProjectsClient(emptyList())
            projects.failProjects = true
            val viewModel = ConversationViewModel(idleChatClient, projects)

            viewModel.onIntent(ConversationIntent.LoadWorkspace)
            advanceUntilIdle()

            assertNotNull(viewModel.state.value.error)
            assertFalse(viewModel.state.value.isStreaming)
        }
}
