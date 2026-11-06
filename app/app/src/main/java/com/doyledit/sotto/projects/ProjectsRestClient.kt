// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.projects

/**
 * Manages projects and project notes on the Mac orchestrator (docs/specs/data-and-rest.md
 * sections 4.1, 4.2, 4.11 to 4.15) over the iroh sidecar. Distinct from the read-only
 * [ProjectsClient], which reads the projects the phone's sync mirror holds for the workspace
 * and conversation history: this client talks to the Mac's REST API directly and is the write
 * surface (create, rename, instructions, delete, notes).
 *
 * Every method suspends and throws on a transport fault or a non-2xx status; callers catch
 * and surface the failure.
 */
interface ProjectsRestClient {
    /** Lists every project, following all pages. */
    suspend fun list(): List<ProjectInfo>

    /**
     * Reads one project, or null when the Mac answered that it has no such project (deleted
     * since it was listed). This default finds it in [list]; a client with the single-project
     * route reads only that one.
     */
    suspend fun find(id: String): ProjectInfo? = list().firstOrNull { it.id == id }

    /** Creates a project named [name]. */
    suspend fun create(name: String): ProjectInfo

    /** Renames a project. */
    suspend fun rename(
        id: String,
        name: String,
    ): ProjectInfo

    /** Sets a project's instructions; a null [text] clears them. */
    suspend fun setInstructions(
        id: String,
        text: String?,
    ): ProjectInfo

    /** Deletes a project and, on the Mac, every chat in it. */
    suspend fun delete(id: String)

    /** Reads a project's live notes and the notes-block meter. */
    suspend fun notes(id: String): NotesView

    /** Replaces a note's text as the owner. */
    suspend fun editNote(
        id: String,
        content: String,
    ): NoteInfo

    /** Deletes a note. */
    suspend fun deleteNote(id: String)
}
