// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import com.doyledit.sotto.projects.Project
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Unit tests for the pure project-selection reducers folded into the conversation
 * state. These cover the per-project history guarantees of the epic (issue #4 / #31):
 * the selected bucket names the visible transcript, each bucket keeps its own cached
 * transcript so switching away and back is lossless, and an in-flight turn is settled
 * before it is stashed. No coroutine machinery involved.
 */
class ConversationWorkspaceReducerTest {
    private val planning = Project(id = "planning", name = "Planning Work")
    private val home = Project(id = "home", name = "Home")
    private val recentTurns = listOf(ChatMessage(Role.User, "quick one"), ChatMessage(Role.Assistant, "sure"))
    private val planningTurns = listOf(ChatMessage(Role.User, "launch?"), ChatMessage(Role.Assistant, "soon"))

    @Test
    fun projectsLoadedPopulatesTheListWithoutDisturbingTheTranscript() {
        val state = ConversationUiState(messages = recentTurns)
        val loaded = reduceProjectsLoaded(state, listOf(planning, home))
        assertEquals(listOf(planning, home), loaded.projects)
        assertEquals(recentTurns, loaded.messages)
    }

    @Test
    fun defaultSelectionIsTheRecentBucketWithAnEmptyTranscript() {
        assertNull(ConversationUiState().selectedProjectId)
        assertTrue(ConversationUiState().messages.isEmpty())
    }

    @Test
    fun selectingAnUnseenProjectClearsTheTranscriptUntilHistoryLoads() {
        val state = reduceProjectsLoaded(ConversationUiState(), listOf(planning))
        val selected = reduceProjectSelected(state, "planning")
        assertEquals("planning", selected.selectedProjectId)
        assertTrue(selected.messages.isEmpty())
        assertFalse(selected.hasHistoryFor("planning"))
    }

    @Test
    fun historyLoadsUnderTheSelectedBucketAndBecomesTheTranscript() {
        val state = reduceProjectSelected(ConversationUiState(), "planning")
        val loaded = reduceHistoryLoaded(state, "planning", planningTurns)
        assertEquals(planningTurns, loaded.messages)
        assertTrue(loaded.hasHistoryFor("planning"))
    }

    @Test
    fun historyForANonSelectedBucketIsCachedButNotShown() {
        val state = ConversationUiState(selectedProjectId = null, messages = recentTurns)
        val loaded = reduceHistoryLoaded(state, "planning", planningTurns)
        assertEquals(recentTurns, loaded.messages)
        assertTrue(loaded.hasHistoryFor("planning"))
    }

    @Test
    fun switchingProjectsStashesAndRestoresEachTranscript() {
        var state = ConversationUiState(messages = recentTurns, selectedProjectId = null)
        state = reduceProjectSelected(state, "planning")
        state = reduceHistoryLoaded(state, "planning", planningTurns)
        assertEquals(planningTurns, state.messages)

        val back = reduceProjectSelected(state, null)
        assertEquals(recentTurns, back.messages)
        // Planning stays cached, so returning to it needs no reload.
        assertTrue(back.hasHistoryFor("planning"))
        assertEquals(planningTurns, reduceProjectSelected(back, "planning").messages)
    }

    @Test
    fun reselectingTheCurrentProjectIsANoOp() {
        val state = ConversationUiState(selectedProjectId = "planning", messages = planningTurns)
        assertEquals(state, reduceProjectSelected(state, "planning"))
    }

    @Test
    fun switchingAwayFinalizesAnInFlightTurnBeforeStashingIt() {
        val streaming =
            ConversationUiState(
                messages =
                    listOf(
                        ChatMessage(Role.User, "hi"),
                        ChatMessage(Role.Assistant, "partial", isStreaming = true),
                    ),
                isStreaming = true,
                selectedProjectId = null,
            )
        val switched = reduceProjectSelected(streaming, "planning")
        assertFalse(switched.isStreaming)
        assertTrue(switched.messages.isEmpty())
        val stashedRecent = switched.histories.getValue(null)
        assertFalse("stashed turn is settled, not left streaming", stashedRecent.last().isStreaming)
        assertEquals("partial", stashedRecent.last().content)
    }
}
