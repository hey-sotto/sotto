// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import com.doyledit.sotto.chat.Chat
import com.doyledit.sotto.chat.ConversationIntent
import com.doyledit.sotto.projects.ProjectInfo
import com.doyledit.sotto.projects.shownProjects
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Unit tests for [drawerSections] and [chatMenuItems], the pure presenters behind the drawer's
 * Pinned, Projects and Recents sections, the Voice commands count, and each chat's menu.
 */
class DrawerSectionsTest {
    private val default = ProjectInfo(id = "d", name = "default", isDefault = true)
    private val work = ProjectInfo(id = "p-work", name = "Work")
    private val home = ProjectInfo(id = "p-home", name = "Home")
    private val projects = listOf(default, work, home)

    private fun chat(
        id: String,
        projectId: String? = "d",
        activity: Double = 1.0,
        hidden: Boolean = false,
        pinned: Boolean = false,
    ) = Chat(id = id, projectId = projectId, lastActivityAt = activity, hidden = hidden, pinned = pinned)

    /** A leftover copy of the default project, as earlier restarts left on the Mac. */
    private val leftover = ProjectInfo(id = "d2", name = "default")

    @Test
    fun hiddenChatsOnlyCountedInVoice() {
        val chats =
            listOf(
                chat("visible"),
                chat("wake-1", hidden = true),
                chat("wake-pinned", hidden = true, pinned = true),
                chat("wake-in-project", projectId = "p-work", hidden = true),
            )

        val sections = drawerSections(chats, projects)

        assertEquals(3, sections.voiceCount)
        assertEquals(listOf("visible"), sections.recents.map { it.id })
        assertTrue(sections.pinned.isEmpty())
        assertTrue(sections.projects.all { group -> group.chats.isEmpty() })
    }

    @Test
    fun pinnedProjectChatShowsInBoth() {
        val chats = listOf(chat("plan", projectId = "p-work", pinned = true))

        val sections = drawerSections(chats, projects)

        assertEquals(listOf("plan"), sections.pinned.map { it.id })
        val workGroup = sections.projects.single { it.project.id == "p-work" }
        assertEquals(listOf("plan"), workGroup.chats.map { it.id })
        assertTrue(sections.recents.isEmpty())
    }

    @Test
    fun defaultProjectNeverAProject() {
        val chats = listOf(chat("a"), chat("b", projectId = null))

        val sections = drawerSections(chats, projects)

        assertFalse(sections.projects.any { it.project.isDefault })
        assertEquals(setOf("p-work", "p-home"), sections.projects.map { it.project.id }.toSet())
        // A chat in the default project, or with no project at all, is "not in a project".
        assertEquals(setOf("a", "b"), sections.recents.map { it.id }.toSet())
    }

    @Test
    fun recentsExcludePinned() {
        val chats = listOf(chat("pinned", pinned = true), chat("plain"))

        val sections = drawerSections(chats, projects)

        assertEquals(listOf("plain"), sections.recents.map { it.id })
        assertEquals(listOf("pinned"), sections.pinned.map { it.id })
    }

    @Test
    fun orderingByLastActivity() {
        val chats =
            listOf(
                chat("old", activity = 1.0),
                chat("new", activity = 3.0),
                chat("mid", activity = 2.0),
                chat("p-old", projectId = "p-work", activity = 1.0, pinned = true),
                chat("p-new", projectId = "p-work", activity = 5.0, pinned = true),
            )

        val sections = drawerSections(chats, projects)

        assertEquals(listOf("new", "mid", "old"), sections.recents.map { it.id })
        assertEquals(listOf("p-new", "p-old"), sections.pinned.map { it.id })
        val work = sections.projects.single { it.project.id == "p-work" }
        assertEquals(listOf("p-new", "p-old"), work.chats.map { it.id })
    }

    @Test
    fun projectsAreOrderedByTheirNewestChat() {
        val chats =
            listOf(chat("w", projectId = "p-work", activity = 1.0), chat("h", projectId = "p-home", activity = 4.0))

        val sections = drawerSections(chats, projects)

        assertEquals(listOf("p-home", "p-work"), sections.projects.map { it.project.id })
    }

    @Test
    fun aChatInAnUnknownProjectFallsBackToRecents() {
        // The projects read failed (or has not landed yet): the drawer still shows every chat.
        val chats = listOf(chat("a", projectId = "p-work"), chat("b"))

        val sections = drawerSections(chats, emptyList())

        assertTrue(sections.projects.isEmpty())
        assertEquals(setOf("a", "b"), sections.recents.map { it.id }.toSet())
    }

    @Test
    fun keepOnlyOnHiddenChats() {
        val hidden = chatMenuItems(chat("h", hidden = true), projects)
        val visible = chatMenuItems(chat("v"), projects)

        assertTrue(ChatMenuItem.Keep in hidden)
        assertFalse(ChatMenuItem.Keep in visible)
    }

    @Test
    fun sharingOnlyOfferedInARealProject() {
        val inDefault = chatMenuItems(chat("a"), projects)
        val privateInProject = chatMenuItems(chat("b", projectId = "p-work"), projects)
        val sharedInProject = chatMenuItems(chat("c", projectId = "p-work").copy(shared = true), projects)

        assertFalse(ChatMenuItem.MakeShared in inDefault || ChatMenuItem.MakePrivate in inDefault)
        assertTrue(ChatMenuItem.MakeShared in privateInProject)
        assertTrue(ChatMenuItem.MakePrivate in sharedInProject)
    }

    @Test
    fun menuOffersPinOrUnpinThenMoveRenameDelete() {
        val unpinned = chatMenuItems(chat("a"), projects)
        val pinned = chatMenuItems(chat("b", pinned = true), projects)

        assertEquals(
            listOf(ChatMenuItem.Pin, ChatMenuItem.MoveToProject, ChatMenuItem.Rename, ChatMenuItem.Delete),
            unpinned,
        )
        assertTrue(ChatMenuItem.Unpin in pinned)
        assertFalse(ChatMenuItem.Pin in pinned)
    }

    @Test
    fun moveTargetsAreTheRealProjectsPlusNoProject() {
        val targets = moveTargets(chat("a", projectId = "p-work"), projects)

        assertEquals(listOf(null, "p-work", "p-home"), targets.map { it.projectId })
        assertEquals("No project", targets.first().label)
        assertEquals(listOf(false, true, false), targets.map { it.current })
    }

    @Test
    fun menuActionsBecomeTheirIntents() {
        assertEquals(ConversationIntent.KeepChat("c"), chatActionIntent("c", ChatAction.Keep))
        assertEquals(ConversationIntent.PinChat("c", true), chatActionIntent("c", ChatAction.SetPinned(true)))
        assertEquals(ConversationIntent.MoveChat("c", null), chatActionIntent("c", ChatAction.Move(null)))
        assertEquals(ConversationIntent.SetShared("c", false), chatActionIntent("c", ChatAction.SetShared(false)))
        assertEquals(ConversationIntent.RenameChat("c", "Trip"), chatActionIntent("c", ChatAction.Rename("Trip")))
        assertEquals(ConversationIntent.DeleteChat("c"), chatActionIntent("c", ChatAction.Delete))
    }

    @Test
    fun aLeftoverDefaultIsNeverAProjectAndItsChatsAreRecents() {
        val named = ProjectInfo(id = "p-named", name = " default ", instructions = "Be brief.")
        val chats = listOf(chat("old", projectId = "d2"), chat("named", projectId = "p-named"))

        val sections = drawerSections(chats, projects + leftover + named)

        assertEquals(listOf("p-work", "p-home", "p-named").sorted(), sections.projects.map { it.project.id }.sorted())
        assertEquals(listOf("old"), sections.recents.map { it.id })
        // A chat in a leftover copy offers no sharing: it is "No project".
        assertFalse(ChatMenuItem.MakeShared in chatMenuItems(chat("old", projectId = "d2"), projects + leftover))
    }

    @Test
    fun onlyAnExactUninstructedNonDefaultDefaultIsALeftover() {
        assertTrue(leftover.isLeftoverDefault)
        assertTrue(ProjectInfo("d3", "  default ", instructions = " ").isLeftoverDefault)
        assertFalse(default.isLeftoverDefault)
        assertFalse(ProjectInfo("d4", "Default").isLeftoverDefault)
        assertFalse(ProjectInfo("d5", "default", instructions = "Be brief.").isLeftoverDefault)
        assertEquals(listOf(work, home), shownProjects(listOf(default, work, leftover, home)))
    }

    @Test
    fun theMovePickerLeavesOutLeftoversAndMarksTheirChatsNoProject() {
        val targets = moveTargets(chat("old", projectId = "d2"), projects + leftover)

        assertEquals(listOf(null, "p-work", "p-home"), targets.map { it.projectId })
        assertEquals(listOf(true, false, false), targets.map { it.current })
    }

    @Test
    fun theMovePickerMarksNothingWhenTheChatsProjectIsUnknown() {
        // The projects read failed (or has not landed): no guess at where the chat lives.
        assertEquals(listOf(false), moveTargets(chat("a", projectId = "p-work"), emptyList()).map { it.current })
        assertEquals(
            listOf(false, false, false),
            moveTargets(chat("a", projectId = "p-gone"), projects).map { it.current },
        )
        // A chat with no project at all is in "No project" whatever the phone knows.
        assertEquals(listOf(true), moveTargets(chat("a", projectId = null), emptyList()).map { it.current })
    }

    @Test
    fun rowTagsShowThePinUnderItsProjectAndTheSharingOfProjectChats() {
        val pinnedShared = chat("a", projectId = "p-work", pinned = true).copy(shared = true)

        assertEquals(ChatRowTags(pinned = true, sharing = "Shared"), chatRowTags(pinnedShared, projects, true))
        // Under Pinned the section already says it is pinned.
        assertEquals(ChatRowTags(pinned = false, sharing = "Shared"), chatRowTags(pinnedShared, projects, false))
        assertEquals(
            ChatRowTags(pinned = false, sharing = "Private"),
            chatRowTags(chat("b", projectId = "p-work"), projects, true),
        )
        // A chat in no project, or one the phone cannot place, has no sharing to show.
        assertEquals(ChatRowTags(pinned = false, sharing = null), chatRowTags(chat("c"), projects, false))
        assertEquals(
            ChatRowTags(pinned = false, sharing = null),
            chatRowTags(chat("d", projectId = "p-gone"), projects, false),
        )
    }
}
