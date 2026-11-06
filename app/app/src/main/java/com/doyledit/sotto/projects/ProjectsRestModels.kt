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
)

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
