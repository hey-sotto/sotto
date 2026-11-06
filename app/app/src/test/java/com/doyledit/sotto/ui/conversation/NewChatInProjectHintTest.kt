// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import com.doyledit.sotto.chat.ConversationUiState
import com.doyledit.sotto.projects.ProjectInfo
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** The line that says a new conversation is filed under a project before its first turn. */
class NewChatInProjectHintTest {
    private val projects = listOf(ProjectInfo("d", "default", isDefault = true), ProjectInfo("p1", "Trips"))

    @Test
    fun aNewChatInAProjectNamesIt() {
        val hint = newChatInProjectHint(ConversationUiState(selectedChatProjectId = "p1", drawerProjects = projects))

        assertEquals(NewChatInProjectHint("New chat in Trips", "New chat in project Trips"), hint)
    }

    @Test
    fun aProjectThePhoneHasNotReadYetIsStillSaid() {
        val hint = newChatInProjectHint(ConversationUiState(selectedChatProjectId = "p9", drawerProjects = projects))

        assertEquals("New chat in a project", hint?.text)
    }

    @Test
    fun noHintOnceBoundOrWithoutAProject() {
        assertNull(newChatInProjectHint(ConversationUiState()))
        assertNull(
            newChatInProjectHint(
                ConversationUiState(selectedChatId = "c1", selectedChatProjectId = "p1", drawerProjects = projects),
            ),
        )
        assertNull(newChatInProjectHint(ConversationUiState(selectedChatProjectId = "d", drawerProjects = projects)))
    }
}
