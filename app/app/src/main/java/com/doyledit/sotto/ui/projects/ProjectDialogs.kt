// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.projects

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.unit.dp
import com.doyledit.sotto.projects.isReservedProjectName

// The project screen's dialogs (and the drawer's New project dialog): naming, instructions,
// the note editor, and the two delete confirmations. Destructive actions are never one tap.

/**
 * Asks for a name: the drawer's "New project", and the project screen's Rename. A blank name,
 * one over [PROJECT_NAME_LIMIT] characters, or the default project's own name
 * ([isReservedProjectName]) cannot be confirmed.
 *
 * @param title the dialog's title.
 * @param confirmLabel the confirm button's word.
 * @param current the name to start from.
 */
@Composable
fun ProjectNameDialog(
    title: String,
    confirmLabel: String,
    current: String,
    onConfirm: (String) -> Unit,
    onDismiss: () -> Unit,
) {
    var draft by rememberSaveable { mutableStateOf(current) }
    val trimmed = draft.trim()
    val problem =
        when {
            trimmed.length > PROJECT_NAME_LIMIT -> "At most $PROJECT_NAME_LIMIT characters."
            isReservedProjectName(trimmed) -> PROJECT_NAME_RESERVED
            else -> null
        }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(title) },
        text = {
            OutlinedTextField(
                value = draft,
                onValueChange = { draft = it },
                singleLine = true,
                label = { Text("Name") },
                isError = problem != null,
                supportingText = problem?.let { { Text(it) } },
            )
        },
        confirmButton = {
            TextButton(
                onClick = { onConfirm(trimmed) },
                enabled = trimmed.isNotEmpty() && problem == null && trimmed != current.trim(),
            ) {
                Text(confirmLabel)
            }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
    )
}

/** Rename a project. */
@Composable
internal fun RenameProjectDialog(
    current: String,
    onConfirm: (String) -> Unit,
    onDismiss: () -> Unit,
) {
    ProjectNameDialog("Rename project", "Save", current, onConfirm, onDismiss)
}

/** Edit a project's instructions; saving an empty field clears them. */
@Composable
internal fun InstructionsDialog(
    current: String,
    onConfirm: (String) -> Unit,
    onDismiss: () -> Unit,
) {
    var draft by rememberSaveable { mutableStateOf(current) }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Instructions") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(
                    "Every chat in this project follows these. Leave it empty for none.",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                OutlinedTextField(value = draft, onValueChange = { draft = it }, minLines = 3, maxLines = 8)
            }
        },
        confirmButton = { TextButton(onClick = { onConfirm(draft) }) { Text("Save") } },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
    )
}

/** Confirm deleting a project, saying that its chats go with it. */
@Composable
internal fun DeleteProjectDialog(
    name: String,
    chatCount: Int,
    onConfirm: () -> Unit,
    onDismiss: () -> Unit,
) {
    val chats =
        when (chatCount) {
            0 -> "It has no chats."
            1 -> "Its 1 chat will be deleted with it."
            else -> "Its $chatCount chats will be deleted with it."
        }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Delete project?") },
        text = {
            Text(
                "\"$name\", its notes and its instructions will be permanently removed from your Mac. $chats " +
                    "To keep a chat, move it out of the project first.",
            )
        },
        confirmButton = {
            TextButton(onClick = onConfirm) { Text("Delete", color = MaterialTheme.colorScheme.error) }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
    )
}

/**
 * The note editor. Its text lives in the ViewModel ([NoteEdit]), so a failed save keeps it and
 * shows why; the length is counted the way the Mac stores the note, and Save stays off past
 * [NOTE_CONTENT_LIMIT] characters.
 */
@Composable
internal fun NoteEditDialog(
    edit: NoteEdit,
    onIntent: (ProjectIntent) -> Unit,
) {
    val over = noteLength(edit.draft) > NOTE_CONTENT_LIMIT
    AlertDialog(
        onDismissRequest = { onIntent(ProjectIntent.CancelEditNote) },
        title = { Text("Edit note") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(
                    "Sotto never rewrites a note you edited.",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                OutlinedTextField(
                    value = edit.draft,
                    onValueChange = { onIntent(ProjectIntent.EditDraftChanged(it)) },
                    minLines = 2,
                    maxLines = 6,
                    isError = over || edit.error != null,
                    supportingText = { Text(edit.error ?: noteLengthLabel(edit.draft)) },
                )
            }
        },
        confirmButton = {
            TextButton(
                onClick = { onIntent(ProjectIntent.SaveNote) },
                enabled = canSaveNote(edit.draft) && !edit.saving,
            ) {
                Text("Save")
            }
        },
        dismissButton = { TextButton(onClick = { onIntent(ProjectIntent.CancelEditNote) }) { Text("Cancel") } },
    )
}

/** Confirm deleting a note. */
@Composable
internal fun DeleteNoteDialog(
    onConfirm: () -> Unit,
    onDismiss: () -> Unit,
) {
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Delete this note?") },
        text = { Text("Sotto will not write this note again.") },
        confirmButton = {
            TextButton(onClick = onConfirm) { Text("Delete", color = MaterialTheme.colorScheme.error) }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
    )
}
