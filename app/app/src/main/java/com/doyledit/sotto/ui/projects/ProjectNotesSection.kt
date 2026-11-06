// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.projects

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyListScope
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import com.doyledit.sotto.projects.NoteInfo
import com.doyledit.sotto.ui.a11y.SpokenText
import com.doyledit.sotto.ui.a11y.decorative
import com.doyledit.sotto.ui.a11y.labelled
import com.doyledit.sotto.ui.a11y.readsAs
import com.doyledit.sotto.ui.theme.Teal

/** The teal dot's diameter beside each note. */
private val NOTE_DOT_SIZE = 6.dp

/**
 * The padding above a note's dot that centers it on the first line of the note's text: half of
 * what the line is taller than the dot. Read from the text style's line height, so the dot
 * follows the text at every font scale, however many lines the note wraps to.
 *
 * Arguments:
 *     lineHeight: The height of one line of the note's text.
 *     dotSize: The dot's diameter.
 */
fun noteDotTopPadding(
    lineHeight: Dp,
    dotSize: Dp,
): Dp = ((lineHeight - dotSize) / 2).coerceAtLeast(0.dp)

/**
 * The notes section: what notes are, the meter, then one group per source chat (its title,
 * which opens the chat, its note count and date), each note under it with a teal dot centered on
 * its first line and its Edit and Delete actions. An older Mac shows a quiet notice instead.
 */
internal fun LazyListScope.notesSection(
    state: ProjectUiState,
    onIntent: (ProjectIntent) -> Unit,
) {
    item {
        Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
            SectionHeading("Notes")
            Text(
                "Short notes from this project's shared chats. Every chat in the project reads them.",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            state.meter?.let { meter -> NotesMeter(meter, state.tokensUsed, state.tokenCap) }
        }
    }
    val notice = state.notesNotice
    when {
        notice != null -> item { QuietLine(notice) }
        state.notesLoaded && state.noteGroups.isEmpty() ->
            item { QuietLine("No notes yet. Notes come from the chats marked shared below.") }
    }
    for (group in state.noteGroups) {
        item(key = "group-${group.chatId}") {
            NoteGroupHeading(group, onOpen = group.chatId?.let { id -> { onIntent(ProjectIntent.OpenChat(id)) } })
        }
        items(group.notes, key = { "note-${it.id}" }) { note ->
            NoteRow(note, onEdit = { onIntent(ProjectIntent.StartEditNote(note.id)) }) {
                onIntent(ProjectIntent.DeleteNote(note.id))
            }
        }
    }
}

@Composable
private fun QuietLine(text: String) {
    Text(text, style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
}

/**
 * The meter: a bar (decorative, since it changes as notes do) and the sentence it stands for
 * ([ProjectUiState.meter], the line the tests pin), which is what a screen reader says.
 */
@Composable
private fun NotesMeter(
    meter: String,
    tokensUsed: Int,
    tokenCap: Int,
) {
    val cap = effectiveCap(tokenCap)
    LinearProgressIndicator(
        progress = { (tokensUsed.toFloat() / cap).coerceIn(0f, 1f) },
        color = Teal,
        modifier = Modifier.fillMaxWidth().decorative(),
    )
    Text(
        meter,
        style = MaterialTheme.typography.bodySmall,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
        modifier = Modifier.readsAs(SpokenText.Project.notesMeter(tokensUsed, cap)),
    )
}

/**
 * A group's heading: its chat's name, its note count and date. With a source chat, the name is
 * also the link that opens the chat. For a screen reader the whole heading is one node, a
 * heading that names the group (and, with a chat, a button whose action opens it).
 */
@Composable
private fun NoteGroupHeading(
    group: NoteGroup,
    onOpen: (() -> Unit)?,
) {
    val title = noteGroupTitle(group)
    val summary = noteGroupSummary(group)
    val spoken = SpokenText.Project.noteGroup(title, summary)
    val heading =
        if (onOpen != null) {
            Modifier
                .clickable(role = Role.Button, onClickLabel = SpokenText.Project.OPEN_CHAT, onClick = onOpen)
                .readsAs(spoken, heading = true, role = Role.Button)
        } else {
            Modifier.readsAs(spoken, heading = true)
        }
    Column(modifier = Modifier.padding(top = 8.dp).then(heading)) {
        Text(
            title,
            style = MaterialTheme.typography.titleSmall.copy(fontWeight = FontWeight.SemiBold),
            color = if (onOpen != null) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurface,
            maxLines = 2,
            overflow = TextOverflow.Ellipsis,
        )
        Text(summary, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
    }
}

/**
 * One note: a teal dot vertically centered on the first line of its text, the text, then its
 * Edit and Delete actions. The dot's top padding is computed from the text style's line height
 * ([noteDotTopPadding]), so it follows the text at every font scale and however many lines the
 * note wraps to. Delete is confirmed.
 */
@Composable
private fun NoteRow(
    note: NoteInfo,
    onEdit: () -> Unit,
    onDelete: () -> Unit,
) {
    var confirming by remember { mutableStateOf(false) }
    val style = MaterialTheme.typography.bodyMedium
    // The style's own line height (sp, so it scales with the font); a style without one falls
    // back to its font size, never to a fixed guess.
    val lineHeight = with(LocalDensity.current) { style.lineHeight.takeIf { it.isSp }?.toDp() ?: style.fontSize.toDp() }
    Column {
        Row(verticalAlignment = Alignment.Top, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            Box(
                modifier =
                    Modifier
                        .padding(top = noteDotTopPadding(lineHeight, NOTE_DOT_SIZE))
                        .size(NOTE_DOT_SIZE)
                        .background(Teal, CircleShape)
                        .decorative(),
            )
            Text(
                note.content,
                style = style,
                modifier = Modifier.weight(1f).readsAs(SpokenText.Project.note(note.content)),
            )
        }
        Row(horizontalArrangement = Arrangement.End, modifier = Modifier.fillMaxWidth()) {
            TextButton(
                onClick = onEdit,
                modifier = Modifier.labelled(SpokenText.Project.noteAction("Edit", note.content)),
            ) {
                Text("Edit")
            }
            TextButton(
                onClick = { confirming = true },
                modifier = Modifier.labelled(SpokenText.Project.noteAction("Delete", note.content)),
            ) {
                Text("Delete", color = MaterialTheme.colorScheme.error)
            }
        }
    }
    if (confirming) {
        DeleteNoteDialog(
            onConfirm = {
                confirming = false
                onDelete()
            },
            onDismiss = { confirming = false },
        )
    }
}
