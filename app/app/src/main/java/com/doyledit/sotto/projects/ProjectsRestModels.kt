// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.projects

/** A project as the phone's project management needs it (data-and-rest.md 3.1). */
data class ProjectInfo(
    val id: String,
    val name: String,
    val instructions: String? = null,
    /** True for the implicit default project: a chat in it is "not in a project". */
    val isDefault: Boolean = false,
) {
    /**
     * Whether this is a leftover duplicate of the default project: named exactly "default"
     * (trimmed, case-sensitive), with no instructions, and not the one the Mac marks as the
     * default. Earlier restarts minted these and the Mac leaves them in place, so the phone never
     * shows one as a project, and a chat in one counts as "No project".
     */
    val isLeftoverDefault: Boolean
        get() = !isDefault && isReservedProjectName(name) && instructions.isNullOrBlank()

    /** Whether the phone shows this as a project: neither the default nor a leftover copy of it. */
    val isShownAsProject: Boolean
        get() = !isDefault && !isLeftoverDefault
}

/** The name the Mac gives its default project (and the leftover copies of it). */
private const val DEFAULT_PROJECT_NAME = "default"

/**
 * Whether [name] (trimmed) is the default project's own name, which the phone refuses for a
 * project it creates or renames: a project with that name and no instructions reads as a
 * leftover copy of the default ([ProjectInfo.isLeftoverDefault]), so it would vanish from every
 * list the moment it was made.
 *
 * Arguments:
 *     name: The name as typed.
 */
fun isReservedProjectName(name: String): Boolean = name.trim() == DEFAULT_PROJECT_NAME

/**
 * The projects the phone shows as projects, in the Mac's order: never the default project and
 * never a leftover copy of it ([ProjectInfo.isLeftoverDefault]).
 *
 * Arguments:
 *     projects: The Mac's projects, with the default project marked.
 *
 * Returns: The projects to show.
 */
fun shownProjects(projects: List<ProjectInfo>): List<ProjectInfo> = projects.filter { it.isShownAsProject }

/**
 * A call that needs the Mac on a phone that is not paired with one. The message is the plain
 * sentence a screen shows; a caller can also tell it apart from a Mac that answered "not found".
 */
class MacNotPairedException(
    message: String = "Pair with your Mac in Settings to manage projects.",
) : IllegalStateException(message)

/** One short note a shared chat wrote into its project (data-and-rest.md 3.5). */
data class NoteInfo(
    val id: String,
    val chatId: String? = null,
    val chatTitle: String? = null,
    val content: String,
    val ownerEdited: Boolean = false,
    val createdAt: Double = 0.0,
)

/** A project's live notes with the size of the notes block they render into (4.13). */
data class NotesView(
    val notes: List<NoteInfo> = emptyList(),
    val tokensUsed: Int = 0,
    val tokenCap: Int = 0,
)
