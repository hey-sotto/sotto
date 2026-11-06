// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.DriveFileMove
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.filled.Delete
import androidx.compose.material.icons.filled.Edit
import androidx.compose.material.icons.filled.Group
import androidx.compose.material.icons.filled.Lock
import androidx.compose.material.icons.filled.MoreVert
import androidx.compose.material.icons.filled.PushPin
import androidx.compose.material.icons.outlined.PushPin
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.RadioButton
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
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import com.doyledit.sotto.chat.Chat
import com.doyledit.sotto.chat.ConversationIntent
import com.doyledit.sotto.chat.NotesRemoval

/**
 * One chat row: tap to open the chat, long-press or tap the three-dot overflow for its menu.
 * The menu's entries come from [chatMenuItems] (Keep, Pin or Unpin, Move to project...,
 * Make shared or Make private, Rename, Delete). Delete is confirmed by a dialog before it
 * reaches the Mac (destructive actions are never one-tap), Rename opens a small dialog seeded
 * with the current title, and Move opens a picker over [moveTargets].
 *
 * @param chat the chat this row shows.
 * @param selected whether this is the open chat.
 * @param menu the menu entries and the move picker's choices ([chatMenu]).
 * @param onSelect open this chat.
 * @param onAction apply a menu action to this chat.
 * @param modifier the row's outer modifier (a list's own inset).
 * @param indent extra start padding, for a chat listed under its project.
 * @param titleLines how many lines the title may wrap to: one in the drawer, two in the Voice
 *     commands list, where a voice command's title is its first words.
 * @param tags what the row shows beside its title: a pin glyph under its project, and a chat in
 *     a project's Shared or Private tag ([chatRowTags]).
 */
@Suppress("LongParameterList") // the last four are defaulted; the rest is the row's data and callbacks
@OptIn(ExperimentalFoundationApi::class)
@Composable
fun ChatRow(
    chat: Chat,
    selected: Boolean,
    menu: ChatMenu,
    onSelect: () -> Unit,
    onAction: (ChatAction) -> Unit,
    modifier: Modifier = Modifier,
    indent: Dp = 0.dp,
    titleLines: Int = 1,
    tags: ChatRowTags = ChatRowTags(pinned = false, sharing = null),
) {
    var menuOpen by remember { mutableStateOf(false) }
    Surface(
        shape = RoundedCornerShape(8.dp),
        color = if (selected) MaterialTheme.colorScheme.secondaryContainer else Color.Transparent,
        modifier =
            modifier
                .fillMaxWidth()
                .combinedClickable(onClick = onSelect, onLongClick = { menuOpen = true }),
    ) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(
                text = chatDisplayTitle(chat.title),
                style = MaterialTheme.typography.bodyLarge,
                color =
                    if (selected) {
                        MaterialTheme.colorScheme.onSecondaryContainer
                    } else {
                        MaterialTheme.colorScheme.onSurface
                    },
                maxLines = titleLines,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f).padding(start = 16.dp + indent, top = 10.dp, bottom = 10.dp),
            )
            ChatRowTagsLine(tags, shared = chat.shared)
            ChatRowOverflow(
                title = chat.title,
                menu = menu,
                expanded = menuOpen,
                onExpandedChange = { menuOpen = it },
                onAction = onAction,
            )
        }
    }
}

/** The pin glyph and the Shared or Private tag beside a row's title, when it has them. */
@Composable
private fun ChatRowTagsLine(
    tags: ChatRowTags,
    shared: Boolean,
) {
    if (tags.pinned) {
        Icon(
            Icons.Filled.PushPin,
            contentDescription = "Pinned",
            tint = MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier.padding(start = 8.dp).size(16.dp),
        )
    }
    tags.sharing?.let { label ->
        Text(
            label,
            style = MaterialTheme.typography.labelMedium,
            // Shared is teal (it feeds the project's notes), private is muted, as on the project screen.
            color = if (shared) MaterialTheme.colorScheme.secondary else MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier.padding(start = 8.dp),
        )
    }
}

/** What a chat with no title is called in a list. */
internal fun chatDisplayTitle(title: String?): String = title?.ifBlank { null } ?: "New chat"

/** The dialog the overflow has open, if any. */
private enum class ChatDialog { None, Delete, Rename, Move }

/** The three-dot overflow: the button, the menu, and the confirm, rename and move dialogs. */
@Composable
private fun ChatRowOverflow(
    title: String?,
    menu: ChatMenu,
    expanded: Boolean,
    onExpandedChange: (Boolean) -> Unit,
    onAction: (ChatAction) -> Unit,
) {
    var dialog by remember { mutableStateOf(ChatDialog.None) }
    val display = chatDisplayTitle(title)
    Box {
        IconButton(onClick = { onExpandedChange(true) }) {
            Icon(Icons.Filled.MoreVert, contentDescription = "More options for $display")
        }
        ChatRowMenu(
            expanded = expanded,
            items = menu.items,
            onDismiss = { onExpandedChange(false) },
            onPick = { item ->
                onExpandedChange(false)
                when (item) {
                    ChatMenuItem.Keep -> onAction(ChatAction.Keep)
                    ChatMenuItem.Pin -> onAction(ChatAction.SetPinned(true))
                    ChatMenuItem.Unpin -> onAction(ChatAction.SetPinned(false))
                    ChatMenuItem.MakeShared -> onAction(ChatAction.SetShared(true))
                    ChatMenuItem.MakePrivate -> onAction(ChatAction.SetShared(false))
                    ChatMenuItem.MoveToProject -> dialog = ChatDialog.Move
                    ChatMenuItem.Rename -> dialog = ChatDialog.Rename
                    ChatMenuItem.Delete -> dialog = ChatDialog.Delete
                }
            },
        )
    }
    val close = { dialog = ChatDialog.None }
    when (dialog) {
        ChatDialog.None -> Unit
        ChatDialog.Delete ->
            DeleteChatDialog(
                title = display,
                onConfirm = {
                    close()
                    onAction(ChatAction.Delete)
                },
                onDismiss = close,
            )
        // An unnamed chat seeds the rename field empty, not the "New chat" label, so pressing
        // Save without typing does not persist the placeholder.
        ChatDialog.Rename ->
            RenameChatDialog(
                current = title?.ifBlank { null }.orEmpty(),
                onConfirm = {
                    close()
                    onAction(ChatAction.Rename(it))
                },
                onDismiss = close,
            )
        ChatDialog.Move ->
            MoveChatDialog(
                targets = menu.moveTargets,
                onPick = { target ->
                    close()
                    if (!target.current) onAction(ChatAction.Move(target.projectId))
                },
                onDismiss = close,
            )
    }
}

@Composable
private fun ChatRowMenu(
    expanded: Boolean,
    items: List<ChatMenuItem>,
    onDismiss: () -> Unit,
    onPick: (ChatMenuItem) -> Unit,
) {
    DropdownMenu(expanded = expanded, onDismissRequest = onDismiss) {
        for (item in items) {
            val destructive = item == ChatMenuItem.Delete
            DropdownMenuItem(
                text = { Text(item.label) },
                leadingIcon = {
                    Icon(
                        menuIcon(item),
                        contentDescription = null,
                        tint =
                            if (destructive) {
                                MaterialTheme.colorScheme.error
                            } else {
                                MaterialTheme.colorScheme.onSurfaceVariant
                            },
                    )
                },
                onClick = { onPick(item) },
            )
        }
    }
}

private fun menuIcon(item: ChatMenuItem): ImageVector =
    when (item) {
        ChatMenuItem.Keep -> Icons.Filled.Check
        ChatMenuItem.Pin -> Icons.Filled.PushPin
        ChatMenuItem.Unpin -> Icons.Outlined.PushPin
        ChatMenuItem.MoveToProject -> Icons.AutoMirrored.Filled.DriveFileMove
        ChatMenuItem.MakeShared -> Icons.Filled.Group
        ChatMenuItem.MakePrivate -> Icons.Filled.Lock
        ChatMenuItem.Rename -> Icons.Filled.Edit
        ChatMenuItem.Delete -> Icons.Filled.Delete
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

/** The "Move to project..." picker: "No project" and every real project, the current one marked. */
@Composable
private fun MoveChatDialog(
    targets: List<MoveTarget>,
    onPick: (MoveTarget) -> Unit,
    onDismiss: () -> Unit,
) {
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Move to project") },
        text = {
            Column(modifier = Modifier.verticalScroll(rememberScrollState())) {
                for (target in targets) {
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        modifier =
                            Modifier
                                .fillMaxWidth()
                                .selectable(selected = target.current, role = Role.RadioButton) { onPick(target) }
                                .padding(vertical = 4.dp),
                    ) {
                        // The row carries the click and the semantics; the button only shows them.
                        RadioButton(selected = target.current, onClick = null)
                        Text(
                            target.label,
                            style = MaterialTheme.typography.bodyLarge,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                            modifier = Modifier.padding(start = 12.dp),
                        )
                    }
                }
            }
        },
        confirmButton = {},
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
    )
}

/**
 * Asks before a Make private or Move that removes a shared chat's notes from its project
 * ([NotesRemoval]): the Mac drops them the moment the chat stops feeding the project, the ones
 * the owner edited too.
 */
@Composable
internal fun NotesRemovalDialog(
    removal: NotesRemoval,
    onIntent: (ConversationIntent) -> Unit,
) {
    val cancel = { onIntent(ConversationIntent.CancelNotesRemoval) }
    AlertDialog(
        onDismissRequest = cancel,
        title = { Text(removal.title) },
        text = { Text(removal.message) },
        confirmButton = {
            TextButton(onClick = { onIntent(ConversationIntent.ConfirmNotesRemoval) }) {
                Text(removal.confirmLabel, color = MaterialTheme.colorScheme.error)
            }
        },
        dismissButton = { TextButton(onClick = cancel) { Text("Cancel") } },
    )
}
