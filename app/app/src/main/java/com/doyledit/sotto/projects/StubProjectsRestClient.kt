// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.projects

/**
 * A [ProjectsRestClient] for an unpaired phone. Every call fails with [MacNotPairedException],
 * the listing too: an empty listing would read as "every project was deleted", which is not
 * what an unpaired phone knows.
 */
object StubProjectsRestClient : ProjectsRestClient {
    override suspend fun list(): List<ProjectInfo> = unpaired()

    override suspend fun find(id: String): ProjectInfo? = unpaired()

    override suspend fun create(name: String): ProjectInfo = unpaired()

    override suspend fun rename(
        id: String,
        name: String,
    ): ProjectInfo = unpaired()

    override suspend fun setInstructions(
        id: String,
        text: String?,
    ): ProjectInfo = unpaired()

    override suspend fun delete(id: String) = unpaired()

    override suspend fun notes(id: String): NotesView = unpaired()

    override suspend fun editNote(
        id: String,
        content: String,
    ): NoteInfo = unpaired()

    override suspend fun deleteNote(id: String) = unpaired()

    private fun unpaired(): Nothing = throw MacNotPairedException()
}
