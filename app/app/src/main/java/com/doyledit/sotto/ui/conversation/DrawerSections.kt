// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import com.doyledit.sotto.chat.Chat
import com.doyledit.sotto.projects.ProjectInfo

/**
 * The drawer's chat list, split into its sections. Pure data, built by [drawerSections].
 *
 * @property pinned the pinned chats that are not hidden, wherever they live.
 * @property projects one group per real project (never the default project).
 * @property recents the chats in no project that are neither pinned nor hidden.
 * @property voiceCount how many hidden voice chats the Voice commands row holds.
 */
data class DrawerSections(
    val pinned: List<Chat>,
    val projects: List<ProjectGroup>,
    val recents: List<Chat>,
    val voiceCount: Int,
)

/**
 * One project in the drawer with its chats, pinned ones included (a pinned project chat shows
 * both here and under Pinned).
 */
data class ProjectGroup(
    val project: ProjectInfo,
    val chats: List<Chat>,
)

/**
 * Splits the chat list into the drawer's sections. A chat whose project is the default
 * project, is null, or is a project the phone does not know (the projects read failed or has
 * not landed) is "not in a project" and belongs to Recents, so the drawer never drops a chat.
 * Hidden voice chats appear in no section; they are only counted for the Voice commands row.
 * Every list is newest activity first; projects are ordered by their newest chat, and a
 * project with no chats keeps the Mac's listing order after the rest.
 *
 * Arguments:
 *     chats: Every chat the Mac listed, hidden ones included.
 *     projects: The Mac's projects, with the default project marked.
 *
 * Returns: The drawer's sections.
 */
fun drawerSections(
    chats: List<Chat>,
    projects: List<ProjectInfo>,
): DrawerSections {
    val realProjects = projects.filterNot { it.isDefault }
    val realIds = realProjects.mapTo(HashSet()) { it.id }
    val visible = chats.filterNot { it.hidden }.sortedByDescending { it.lastActivityAt }
    val groups =
        realProjects
            .map { project -> ProjectGroup(project, visible.filter { it.projectId == project.id }) }
            .sortedByDescending { group -> group.chats.firstOrNull()?.lastActivityAt ?: Double.NEGATIVE_INFINITY }
    return DrawerSections(
        pinned = visible.filter { it.pinned },
        projects = groups,
        recents = visible.filter { !it.pinned && it.projectId !in realIds },
        voiceCount = chats.count { it.hidden },
    )
}

/** One entry of a chat's long-press and three-dot menu, in the order the menu lists them. */
enum class ChatMenuItem(val label: String) {
    Keep("Keep"),
    Pin("Pin"),
    Unpin("Unpin"),
    MoveToProject("Move to project..."),
    MakeShared("Make shared"),
    MakePrivate("Make private"),
    Rename("Rename"),
    Delete("Delete"),
}

/**
 * The menu a chat offers. Keep appears only on a hidden voice chat; Make shared or Make
 * private only on a chat in a real project (the Mac refuses to share a chat outside one), and
 * not when the phone does not know the chat's project.
 *
 * Arguments:
 *     chat: The chat whose menu is opening.
 *     projects: The Mac's projects, with the default project marked.
 *
 * Returns: The menu entries, in display order.
 */
fun chatMenuItems(
    chat: Chat,
    projects: List<ProjectInfo>,
): List<ChatMenuItem> =
    buildList {
        if (chat.hidden) add(ChatMenuItem.Keep)
        add(if (chat.pinned) ChatMenuItem.Unpin else ChatMenuItem.Pin)
        add(ChatMenuItem.MoveToProject)
        if (inRealProject(chat, projects)) add(if (chat.shared) ChatMenuItem.MakePrivate else ChatMenuItem.MakeShared)
        add(ChatMenuItem.Rename)
        add(ChatMenuItem.Delete)
    }

/**
 * Everything a chat row's menu needs: its entries and the move picker's choices.
 *
 * @property items the menu entries, in order ([chatMenuItems]).
 * @property moveTargets the move picker's choices ([moveTargets]).
 */
data class ChatMenu(
    val items: List<ChatMenuItem>,
    val moveTargets: List<MoveTarget>,
)

/**
 * The menu for one chat.
 *
 * Arguments:
 *     chat: The chat whose row is drawn.
 *     projects: The Mac's projects, with the default project marked.
 *
 * Returns: The chat's menu entries and move choices.
 */
fun chatMenu(
    chat: Chat,
    projects: List<ProjectInfo>,
): ChatMenu = ChatMenu(chatMenuItems(chat, projects), moveTargets(chat, projects))

/**
 * One choice in the "Move to project..." picker.
 *
 * @property projectId the project to move into, or null for "No project" (sent as the default
 *     project's id).
 * @property label what the picker shows.
 * @property current whether the chat already lives there.
 */
data class MoveTarget(
    val projectId: String?,
    val label: String,
    val current: Boolean,
)

/** What the move picker calls the default project. */
const val NO_PROJECT_LABEL: String = "No project"

/**
 * The move picker's choices: "No project" first, then every real project in the Mac's order.
 *
 * Arguments:
 *     chat: The chat being moved.
 *     projects: The Mac's projects, with the default project marked.
 *
 * Returns: The choices, with the chat's current place marked.
 */
fun moveTargets(
    chat: Chat,
    projects: List<ProjectInfo>,
): List<MoveTarget> {
    val inProject = inRealProject(chat, projects)
    return listOf(MoveTarget(null, NO_PROJECT_LABEL, current = !inProject)) +
        projects
            .filterNot { it.isDefault }
            .map { MoveTarget(it.id, it.name, current = it.id == chat.projectId) }
}

private fun inRealProject(
    chat: Chat,
    projects: List<ProjectInfo>,
): Boolean = projects.any { !it.isDefault && it.id == chat.projectId }
