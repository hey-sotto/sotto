// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.doyledit.sotto.chat.ConversationUiState
import com.doyledit.sotto.ui.a11y.SpokenText
import com.doyledit.sotto.ui.a11y.readsAs

/**
 * The line a conversation started with "New chat in this project" shows until its first turn
 * binds it to a chat, so it cannot be mistaken for a plain New chat.
 *
 * @property text what the line shows, "New chat in Trips".
 * @property spoken what a screen reader says.
 */
data class NewChatInProjectHint(val text: String, val spoken: String)

/**
 * The hint for [state], or null when the conversation is bound to a chat, is a plain New chat,
 * or names the default project (which is "no project").
 *
 * Arguments:
 *     state: The conversation's state.
 *
 * Returns: The hint to show above the composer, or null.
 */
fun newChatInProjectHint(state: ConversationUiState): NewChatInProjectHint? {
    val projectId = state.selectedChatProjectId?.takeIf { state.selectedChatId == null }
    val project = state.drawerProjects.firstOrNull { it.id == projectId }
    if (projectId == null || project?.isDefault == true) return null
    val name = project?.name
    return NewChatInProjectHint(
        text = if (name == null) "New chat in a project" else "New chat in $name",
        spoken = SpokenText.Project.newChatIn(name),
    )
}

/** The muted one-line hint above the composer. */
@Composable
internal fun NewChatInProjectLine(hint: NewChatInProjectHint) {
    Text(
        hint.text,
        style = MaterialTheme.typography.bodySmall,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
        maxLines = 1,
        overflow = TextOverflow.Ellipsis,
        modifier =
            Modifier
                .fillMaxWidth()
                .padding(horizontal = 16.dp, vertical = 4.dp)
                .readsAs(hint.spoken),
    )
}
