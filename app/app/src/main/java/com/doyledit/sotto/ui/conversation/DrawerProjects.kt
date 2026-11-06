// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.KeyboardArrowRight
import androidx.compose.material.icons.filled.CreateNewFolder
import androidx.compose.material.icons.filled.Folder
import androidx.compose.material.icons.filled.KeyboardArrowDown
import androidx.compose.material.icons.outlined.Info
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationDrawerItem
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.doyledit.sotto.chat.Chat
import com.doyledit.sotto.ui.a11y.SpokenText
import com.doyledit.sotto.ui.a11y.readsAs
import com.doyledit.sotto.ui.projects.ProjectNameDialog

// The drawer's project pieces: a project's header (expand its chats, or open its screen) and
// the "New project" action.

/**
 * A project's header: a folder, its name, and an arrow that shows the state, which together
 * expand or collapse its chats; then a button that opens the project's own screen (its name,
 * instructions, notes and chats).
 */
@Composable
internal fun ProjectHeader(
    group: ProjectGroup,
    expanded: Boolean,
    onToggle: () -> Unit,
    onOpen: () -> Unit,
) {
    Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.fillMaxWidth()) {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            modifier =
                Modifier
                    .weight(1f)
                    .clickable(role = Role.Button, onClick = onToggle)
                    .padding(start = 16.dp, end = 4.dp, top = 10.dp, bottom = 10.dp)
                    .readsAs(
                        SpokenText.projectGroup(group.project.name, group.chats.size),
                        role = Role.Button,
                        state = SpokenText.expansion(expanded),
                    ),
            horizontalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Icon(Icons.Filled.Folder, contentDescription = null, tint = MaterialTheme.colorScheme.onSurfaceVariant)
            Text(
                group.project.name,
                style = MaterialTheme.typography.bodyLarge,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f),
            )
            Icon(
                if (expanded) Icons.Filled.KeyboardArrowDown else Icons.AutoMirrored.Filled.KeyboardArrowRight,
                contentDescription = null,
                tint = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        IconButton(onClick = onOpen) {
            Icon(
                Icons.Outlined.Info,
                contentDescription = SpokenText.Project.open(group.project.name),
                tint = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}

/** "New project": a name dialog, then the project is created on the Mac and the list re-read. */
@Composable
internal fun NewProjectItem(onCreate: (String) -> Unit) {
    var naming by remember { mutableStateOf(false) }
    NavigationDrawerItem(
        icon = { Icon(Icons.Filled.CreateNewFolder, contentDescription = null) },
        label = { Text("New project") },
        selected = false,
        onClick = { naming = true },
    )
    if (naming) {
        ProjectNameDialog(
            title = "New project",
            confirmLabel = "Create",
            current = "",
            onConfirm = {
                naming = false
                onCreate(it)
            },
            onDismiss = { naming = false },
        )
    }
}

/** How far a chat listed under its project is indented. */
internal val PROJECT_CHAT_INDENT = 24.dp

/**
 * One collapsible group per project: its header, then (when open) its chats. Each project starts
 * collapsed unless it holds the open chat; the owner's taps then win, and survive a rotation.
 */
@Composable
internal fun ProjectGroups(
    groups: List<ProjectGroup>,
    selectedChatId: String?,
    onOpenProject: (String) -> Unit,
    row: @Composable (Chat) -> Unit,
) {
    // A HashMap is saveable as it is, so the owner's choices outlive a configuration change.
    var expanded by rememberSaveable { mutableStateOf(HashMap<String, Boolean>()) }
    for (group in groups) {
        val id = group.project.id
        // Keyed by project, so a reorder (projects follow their newest chat) moves each group's
        // rows, and their open menus and dialogs, with it.
        key(id) {
            val open = expanded[id] ?: group.chats.any { it.id == selectedChatId }
            ProjectHeader(
                group = group,
                expanded = open,
                onToggle = { expanded = HashMap(expanded).apply { put(id, !open) } },
                onOpen = { onOpenProject(id) },
            )
            if (open) {
                if (group.chats.isEmpty()) {
                    EmptyLine("No chats in this project yet.", indent = PROJECT_CHAT_INDENT)
                }
                for (chat in group.chats) key(chat.id) { row(chat) }
            }
        }
    }
}
