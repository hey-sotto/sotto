// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.session

/**
 * The device-local session state the app restores on launch so a relaunch resumes where
 * the user left off, rather than snapping back to the "Recent" bucket with an empty
 * composer. It is the small, non-canonical "prefs" state the design keeps in DataStore
 * (not the Room offline mirror the sync engine owns): which project was open and the
 * unsent draft in the composer.
 *
 * [selectedProjectId] is the last-active project, with `null` for the project-less
 * "Recent" bucket, matching [com.doyledit.sotto.chat.ConversationUiState.selectedProjectId].
 * [draft] is the unsent composer text as it stood when last edited, emptied once a turn
 * is sent and (like the live composer) cleared on a project switch, so it is the draft of
 * whichever bucket was last touched, not a per-project stash. The default, an unselected
 * "Recent" bucket with no draft, is a first launch.
 */
data class SessionState(
    val selectedProjectId: String? = null,
    val draft: String = "",
)
