// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.projects

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyListScope
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.Delete
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilledTonalButton
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewmodel.compose.viewModel
import com.doyledit.sotto.chat.Chat
import com.doyledit.sotto.ui.a11y.SpokenText
import com.doyledit.sotto.ui.a11y.readsAs
import com.doyledit.sotto.ui.a11y.sottoHeading
import com.doyledit.sotto.ui.conversation.chatDisplayTitle
import com.doyledit.sotto.ui.conversation.sharingLabel

/**
 * One project, managed from the phone: its name (rename), its instructions (edit), "New chat in
 * this project", its notes grouped by the chat they came from (each editable and deletable), and
 * its chats with their shared or private tag. Delete is confirmed, and says that the project's
 * chats go with it.
 *
 * @param onBack leave the screen.
 * @param onEffect handle a one-shot effect (open a chat, start one, the project changed or is
 *     gone); the navigation host hands it to the conversation.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ProjectScreen(
    onBack: () -> Unit,
    onEffect: (ProjectEffect) -> Unit,
    modifier: Modifier = Modifier,
    viewModel: ProjectViewModel = viewModel(factory = ProjectViewModel.factory(LocalContext.current)),
) {
    val state by viewModel.state.collectAsStateWithLifecycle()
    val latestOnEffect by rememberUpdatedState(onEffect)
    LaunchedEffect(viewModel) {
        viewModel.onIntent(ProjectIntent.Load)
        viewModel.effects.collect { latestOnEffect(it) }
    }
    var confirmDelete by remember { mutableStateOf(false) }
    Scaffold(
        modifier = modifier,
        topBar = {
            TopAppBar(
                title = { Text(state.project?.name ?: "Project", maxLines = 1, overflow = TextOverflow.Ellipsis) },
                navigationIcon = {
                    IconButton(onClick = onBack) {
                        Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = SpokenText.BACK)
                    }
                },
                actions = {
                    if (state.project != null) {
                        IconButton(onClick = { confirmDelete = true }) {
                            Icon(Icons.Filled.Delete, contentDescription = SpokenText.Project.DELETE)
                        }
                    }
                },
            )
        },
    ) { padding ->
        Box(modifier = Modifier.padding(padding).fillMaxSize()) {
            if (state.loading && state.project == null && state.error == null) {
                CircularProgressIndicator(modifier = Modifier.align(Alignment.Center))
            } else {
                ProjectContent(state, viewModel::onIntent)
            }
        }
    }
    if (confirmDelete) {
        DeleteProjectDialog(
            name = state.project?.name.orEmpty(),
            chatCount = state.chatsDeletedWithIt,
            onConfirm = {
                confirmDelete = false
                viewModel.onIntent(ProjectIntent.Delete)
            },
            onDismiss = { confirmDelete = false },
        )
    }
    state.noteEdit?.let { edit -> NoteEditDialog(edit, viewModel::onIntent) }
}

/** The screen's sections, top to bottom, in one scrolling list. */
@Composable
private fun ProjectContent(
    state: ProjectUiState,
    onIntent: (ProjectIntent) -> Unit,
) {
    LazyColumn(
        contentPadding = PaddingValues(horizontal = 16.dp, vertical = 12.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        state.error?.let { error ->
            item {
                Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Text(error, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodyMedium)
                    // A read that failed (no Mac, no answer) can be tried again from here.
                    if (state.loadFailed) {
                        TextButton(onClick = { onIntent(ProjectIntent.Load) }) { Text("Retry") }
                    }
                }
            }
        }
        state.project?.let { project ->
            item { NameSection(project.name, onRename = { onIntent(ProjectIntent.Rename(it)) }) }
            item {
                InstructionsSection(project.instructions, onSave = { onIntent(ProjectIntent.SetInstructions(it)) })
            }
            item {
                FilledTonalButton(onClick = { onIntent(ProjectIntent.NewChat) }, modifier = Modifier.fillMaxWidth()) {
                    Icon(Icons.Filled.Add, contentDescription = null)
                    Text("New chat in this project", modifier = Modifier.padding(start = 8.dp))
                }
            }
            notesSection(state, onIntent)
            chatsSection(state.chats, onOpen = { onIntent(ProjectIntent.OpenChat(it)) })
        }
    }
}

/** What the instructions section says when there are none. */
private const val NO_INSTRUCTIONS = "No instructions. Every chat in this project follows what you write here."

/** A section's heading, which TalkBack's heading navigation jumps between. */
@Composable
internal fun SectionHeading(text: String) {
    Text(
        text,
        style = MaterialTheme.typography.titleMedium,
        modifier = Modifier.padding(top = 8.dp).sottoHeading(),
    )
}

/** The project's name, with Rename. */
@Composable
private fun NameSection(
    name: String,
    onRename: (String) -> Unit,
) {
    var renaming by remember { mutableStateOf(false) }
    Row(verticalAlignment = Alignment.CenterVertically) {
        Text(
            name,
            style = MaterialTheme.typography.headlineSmall,
            modifier = Modifier.weight(1f).sottoHeading(),
        )
        TextButton(onClick = { renaming = true }) { Text("Rename") }
    }
    if (renaming) {
        RenameProjectDialog(
            current = name,
            onConfirm = {
                renaming = false
                onRename(it)
            },
            onDismiss = { renaming = false },
        )
    }
}

/** The project's instructions, which every chat in it carries, with Edit. */
@Composable
private fun InstructionsSection(
    instructions: String?,
    onSave: (String) -> Unit,
) {
    var editing by remember { mutableStateOf(false) }
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Box(modifier = Modifier.weight(1f)) { SectionHeading("Instructions") }
            TextButton(onClick = { editing = true }) { Text("Edit") }
        }
        Text(
            instructions?.ifBlank { null } ?: NO_INSTRUCTIONS,
            style = MaterialTheme.typography.bodyMedium,
            color =
                if (instructions.isNullOrBlank()) {
                    MaterialTheme.colorScheme.onSurfaceVariant
                } else {
                    MaterialTheme.colorScheme.onSurface
                },
        )
    }
    if (editing) {
        InstructionsDialog(
            current = instructions.orEmpty(),
            onConfirm = {
                editing = false
                onSave(it)
            },
            onDismiss = { editing = false },
        )
    }
}

/** The project's chats, each tagged shared or private; tapping one opens it. */
private fun LazyListScope.chatsSection(
    chats: List<Chat>,
    onOpen: (String) -> Unit,
) {
    item { SectionHeading("Chats") }
    if (chats.isEmpty()) {
        item {
            Text(
                "No chats in this project yet.",
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
    items(chats, key = { "chat-${it.id}" }) { chat ->
        Column {
            ProjectChatRow(chat, onOpen = { onOpen(chat.id) })
            HorizontalDivider()
        }
    }
}

/** One chat: its title and its tag. Shared is teal (it feeds the notes), private is muted. */
@Composable
private fun ProjectChatRow(
    chat: Chat,
    onOpen: () -> Unit,
) {
    val title = chatDisplayTitle(chat.title)
    Row(
        verticalAlignment = Alignment.CenterVertically,
        modifier =
            Modifier
                .fillMaxWidth()
                .clickable(role = Role.Button, onClick = onOpen)
                .padding(vertical = 12.dp)
                .readsAs(SpokenText.Project.chat(title, chat.shared), role = Role.Button),
    ) {
        Text(
            title,
            style = MaterialTheme.typography.bodyLarge,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
            modifier = Modifier.weight(1f),
        )
        Text(
            sharingLabel(chat.shared),
            style = MaterialTheme.typography.labelMedium,
            color =
                if (chat.shared) {
                    MaterialTheme.colorScheme.secondary
                } else {
                    MaterialTheme.colorScheme.onSurfaceVariant
                },
            modifier = Modifier.padding(start = 12.dp),
        )
    }
}
