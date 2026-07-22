// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Delete
import androidx.compose.material.icons.filled.Edit
import androidx.compose.material.icons.filled.MoreVert
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp

/**
 * One recent-conversation row: tap to open the chat, long-press or tap the three-dot
 * overflow for a menu offering Rename and Delete. Delete is confirmed by a dialog before
 * it reaches the Mac (destructive actions are never one-tap); Rename opens a small dialog
 * seeded with the current title.
 *
 * @param title the chat's real title, or null when the chat is unnamed.
 * @param selected whether this is the open chat.
 * @param onSelect open this chat.
 * @param onDelete delete this chat once the user confirms.
 * @param onRename rename this chat to the submitted title.
 */
@OptIn(ExperimentalFoundationApi::class)
@Composable
fun ChatRow(
    title: String?,
    selected: Boolean,
    onSelect: () -> Unit,
    onDelete: () -> Unit,
    onRename: (String) -> Unit,
) {
    var menuOpen by remember { mutableStateOf(false) }
    val display = title?.ifBlank { null } ?: "New chat"
    Surface(
        shape = RoundedCornerShape(8.dp),
        color = if (selected) MaterialTheme.colorScheme.secondaryContainer else Color.Transparent,
        modifier =
            Modifier
                .fillMaxWidth()
                .combinedClickable(onClick = onSelect, onLongClick = { menuOpen = true }),
    ) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(
                text = display,
                style = MaterialTheme.typography.bodyLarge,
                color =
                    if (selected) {
                        MaterialTheme.colorScheme.onSecondaryContainer
                    } else {
                        MaterialTheme.colorScheme.onSurface
                    },
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f).padding(start = 16.dp, top = 10.dp, bottom = 10.dp),
            )
            ChatRowOverflow(
                title = title,
                expanded = menuOpen,
                onExpandedChange = { menuOpen = it },
                onDelete = onDelete,
                onRename = onRename,
            )
        }
    }
}

/** The three-dot overflow: the button, the menu, and the confirm and rename dialogs. */
@Composable
private fun ChatRowOverflow(
    title: String?,
    expanded: Boolean,
    onExpandedChange: (Boolean) -> Unit,
    onDelete: () -> Unit,
    onRename: (String) -> Unit,
) {
    var confirmDelete by remember { mutableStateOf(false) }
    var renaming by remember { mutableStateOf(false) }
    val display = title?.ifBlank { null } ?: "New chat"
    // An unnamed chat seeds the rename field empty, not the "New chat" label, so pressing
    // Save without typing does not persist the placeholder.
    val renameSeed = title?.ifBlank { null }.orEmpty()
    Box {
        IconButton(onClick = { onExpandedChange(true) }) {
            Icon(Icons.Filled.MoreVert, contentDescription = "More options for $display")
        }
        ChatRowMenu(
            expanded = expanded,
            onDismiss = { onExpandedChange(false) },
            onRename = {
                onExpandedChange(false)
                renaming = true
            },
            onDelete = {
                onExpandedChange(false)
                confirmDelete = true
            },
        )
    }
    if (confirmDelete) {
        DeleteChatDialog(
            title = display,
            onConfirm = {
                confirmDelete = false
                onDelete()
            },
            onDismiss = { confirmDelete = false },
        )
    }
    if (renaming) {
        RenameChatDialog(
            current = renameSeed,
            onConfirm = {
                renaming = false
                onRename(it)
            },
            onDismiss = { renaming = false },
        )
    }
}

@Composable
private fun ChatRowMenu(
    expanded: Boolean,
    onDismiss: () -> Unit,
    onRename: () -> Unit,
    onDelete: () -> Unit,
) {
    DropdownMenu(expanded = expanded, onDismissRequest = onDismiss) {
        DropdownMenuItem(
            text = { Text("Rename") },
            leadingIcon = { Icon(Icons.Filled.Edit, contentDescription = null) },
            onClick = onRename,
        )
        DropdownMenuItem(
            text = { Text("Delete") },
            leadingIcon = {
                Icon(Icons.Filled.Delete, contentDescription = null, tint = MaterialTheme.colorScheme.error)
            },
            onClick = onDelete,
        )
    }
}

@Composable
private fun DeleteChatDialog(
    title: String,
    onConfirm: () -> Unit,
    onDismiss: () -> Unit,
) {
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Delete chat?") },
        text = { Text("\"$title\" and its messages will be permanently removed from your Mac.") },
        confirmButton = {
            TextButton(onClick = onConfirm) {
                Text("Delete", color = MaterialTheme.colorScheme.error)
            }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
    )
}

@Composable
private fun RenameChatDialog(
    current: String,
    onConfirm: (String) -> Unit,
    onDismiss: () -> Unit,
) {
    var draft by remember { mutableStateOf(current) }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Rename chat") },
        text = {
            OutlinedTextField(
                value = draft,
                onValueChange = { draft = it },
                singleLine = true,
                label = { Text("Title") },
            )
        },
        confirmButton = {
            TextButton(onClick = { onConfirm(draft.trim()) }, enabled = draft.isNotBlank()) {
                Text("Save")
            }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
    )
}
