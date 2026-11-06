// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui

import com.doyledit.sotto.chat.ConversationIntent
import com.doyledit.sotto.ui.projects.ProjectEffect
import com.doyledit.sotto.ui.projects.conversationIntents
import com.doyledit.sotto.ui.projects.leavesScreen
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** What the project screen leaves for the conversation, and in what order it is applied. */
class ConversationHandoffTest {
    @Test
    fun drainingReturnsThePostedIntentsInOrderAndLeavesNone() {
        val handoff = ConversationHandoff()

        handoff.post(ConversationIntent.ProjectsChanged)
        handoff.post(ConversationIntent.SelectChat("c1", "p1"))

        assertEquals(
            listOf(ConversationIntent.ProjectsChanged, ConversationIntent.SelectChat("c1", "p1")),
            handoff.drain(),
        )
        assertTrue(handoff.drain().isEmpty())
        assertTrue(handoff.pending.value.isEmpty())
    }

    @Test
    fun eachProjectEffectBecomesTheDrawersOwnIntent() {
        assertEquals(
            listOf(ConversationIntent.SelectChat("c1", "p1")),
            conversationIntents(ProjectEffect.OpenChat("c1", "p1")),
        )
        assertEquals(
            listOf(ConversationIntent.NewChatInProject("p1")),
            conversationIntents(ProjectEffect.NewChat("p1")),
        )
        assertEquals(listOf(ConversationIntent.ProjectsChanged), conversationIntents(ProjectEffect.ProjectsChanged))
        assertEquals(listOf(ConversationIntent.ProjectDeleted("p1")), conversationIntents(ProjectEffect.Gone("p1")))
    }

    @Test
    fun onlyAProjectChangeStaysOnTheProjectScreen() {
        assertFalse(ProjectEffect.ProjectsChanged.leavesScreen)
        assertTrue(ProjectEffect.Gone("p1").leavesScreen)
        assertTrue(ProjectEffect.OpenChat("c1", "p1").leavesScreen)
        assertTrue(ProjectEffect.NewChat("p1").leavesScreen)
    }
}
