// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.voice

import androidx.activity.compose.BackHandler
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
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.filled.Delete
import androidx.compose.material.icons.filled.PushPin
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewmodel.compose.viewModel
import com.doyledit.sotto.chat.Chat
import com.doyledit.sotto.chat.ChatMessage
import com.doyledit.sotto.chat.Role
import com.doyledit.sotto.ui.a11y.SpokenText
import com.doyledit.sotto.ui.a11y.readsAs
import com.doyledit.sotto.ui.a11y.traversalGroup
import com.doyledit.sotto.ui.conversation.DeleteChatDialog
import com.doyledit.sotto.ui.conversation.MarkdownText
import com.doyledit.sotto.ui.conversation.chatDisplayTitle

/**
 * The Voice commands screen: the chats "Hey Sotto" started, which stay out of the drawer's
 * list until kept. Each row offers Keep, Pin and Delete; tapping a row shows its transcript
 * read-only, which never promotes it (there is no composer, and nothing is sent).
 *
 * @param onBack leave the screen.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun VoiceCommandsScreen(
    onBack: () -> Unit,
    modifier: Modifier = Modifier,
    viewModel: VoiceCommandsViewModel = viewModel(factory = VoiceCommandsViewModel.factory(LocalContext.current)),
) {
    val state by viewModel.state.collectAsStateWithLifecycle()
    LaunchedEffect(Unit) { viewModel.onIntent(VoiceCommandsIntent.Load) }
    val open = state.openChat
    // Back from a transcript returns to the list, not out of the screen.
    BackHandler(enabled = open != null) { viewModel.onIntent(VoiceCommandsIntent.Close) }
    Scaffold(
        modifier = modifier,
        topBar = {
            TopAppBar(
                title = { Text(if (open == null) "Voice commands" else chatDisplayTitle(open.title)) },
                navigationIcon = {
                    val back = { if (open == null) onBack() else viewModel.onIntent(VoiceCommandsIntent.Close) }
                    IconButton(onClick = back) {
                        Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Back")
                    }
                },
            )
        },
    ) { padding ->
        Box(modifier = Modifier.padding(padding).fillMaxSize()) {
            when {
                open != null -> VoiceTranscript(state.transcript, loading = state.transcriptLoading)
                state.loading -> CircularProgressIndicator(modifier = Modifier.align(Alignment.Center))
                else -> VoiceCommandList(state, viewModel::onIntent)
            }
        }
    }
}

@Composable
private fun VoiceCommandList(
    state: VoiceCommandsUiState,
    onIntent: (VoiceCommandsIntent) -> Unit,
) {
    LazyColumn(contentPadding = PaddingValues(vertical = 8.dp)) {
        state.error?.let { error ->
            item {
                Text(
                    error,
                    color = MaterialTheme.colorScheme.error,
                    style = MaterialTheme.typography.bodyMedium,
                    modifier = Modifier.padding(horizontal = 16.dp, vertical = 8.dp),
                )
            }
        }
        if (state.chats.isEmpty() && state.error == null) {
            item {
                Text(
                    "No voice commands. Chats you start with \"Hey Sotto\" wait here until you keep them.",
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    style = MaterialTheme.typography.bodyMedium,
                    modifier = Modifier.padding(16.dp),
                )
            }
        }
        items(state.chats, key = { it.id }) { chat ->
            VoiceCommandRow(chat, onIntent)
            HorizontalDivider()
        }
    }
}

@Composable
private fun VoiceCommandRow(
    chat: Chat,
    onIntent: (VoiceCommandsIntent) -> Unit,
) {
    var confirmDelete by remember { mutableStateOf(false) }
    val title = chatDisplayTitle(chat.title)
    Row(
        verticalAlignment = Alignment.CenterVertically,
        modifier = Modifier.fillMaxWidth().padding(end = 4.dp),
    ) {
        Text(
            title,
            style = MaterialTheme.typography.bodyLarge,
            maxLines = 2,
            overflow = TextOverflow.Ellipsis,
            modifier =
                Modifier
                    .weight(1f)
                    .clickable { onIntent(VoiceCommandsIntent.Open(chat.id)) }
                    .padding(horizontal = 16.dp, vertical = 14.dp),
        )
        IconButton(onClick = { onIntent(VoiceCommandsIntent.Keep(chat.id)) }) {
            Icon(Icons.Filled.Check, contentDescription = "Keep $title")
        }
        IconButton(onClick = { onIntent(VoiceCommandsIntent.Pin(chat.id)) }) {
            Icon(Icons.Filled.PushPin, contentDescription = "Pin $title")
        }
        IconButton(onClick = { confirmDelete = true }) {
            Icon(Icons.Filled.Delete, contentDescription = "Delete $title", tint = MaterialTheme.colorScheme.error)
        }
    }
    if (confirmDelete) {
        DeleteChatDialog(
            title = title,
            onConfirm = {
                confirmDelete = false
                onIntent(VoiceCommandsIntent.Delete(chat.id))
            },
            onDismiss = { confirmDelete = false },
        )
    }
}

/** A voice command's transcript, read-only: the owner's words and Sotto's replies. */
@Composable
private fun VoiceTranscript(
    messages: List<ChatMessage>,
    loading: Boolean,
) {
    if (loading) {
        Box(modifier = Modifier.fillMaxSize()) {
            CircularProgressIndicator(modifier = Modifier.align(Alignment.Center))
        }
        return
    }
    LazyColumn(
        contentPadding = PaddingValues(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        items(messages.size) { index ->
            val message = messages[index]
            if (message.role == Role.User) {
                Text(
                    message.content,
                    style = MaterialTheme.typography.bodyLarge,
                    color = MaterialTheme.colorScheme.primary,
                    modifier = Modifier.fillMaxWidth().readsAs(SpokenText.userTurn(message.content)),
                )
            } else {
                Column(modifier = Modifier.fillMaxWidth().traversalGroup()) {
                    MarkdownText(text = message.content, modifier = Modifier.fillMaxWidth())
                }
            }
        }
    }
}
