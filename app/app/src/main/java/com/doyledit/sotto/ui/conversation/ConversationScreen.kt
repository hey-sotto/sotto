// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewmodel.compose.viewModel
import com.doyledit.sotto.chat.ChatMessage
import com.doyledit.sotto.chat.ConversationIntent
import com.doyledit.sotto.chat.ConversationUiState
import com.doyledit.sotto.chat.ConversationViewModel
import com.doyledit.sotto.chat.Role
import com.doyledit.sotto.transport.LinkStatus
import com.doyledit.sotto.ui.projects.ProjectBar

/**
 * The conversation screen: a project selector above a scrolling transcript above a
 * composer, rendering assistant replies token-by-token as they stream in. State-holding
 * entry point that binds the [ConversationViewModel] and loads the workspace on first
 * show; the visual body lives in [ConversationContent], a pure function of state with
 * no ViewModel dependency.
 */
@Composable
fun ConversationScreen(
    modifier: Modifier = Modifier,
    viewModel: ConversationViewModel = viewModel(factory = ConversationViewModel.stubFactory()),
) {
    val state by viewModel.state.collectAsStateWithLifecycle()
    LaunchedEffect(Unit) { viewModel.onIntent(ConversationIntent.LoadWorkspace) }
    ConversationContent(
        state = state,
        onIntent = viewModel::onIntent,
        modifier = modifier,
    )
}

@Composable
fun ConversationContent(
    state: ConversationUiState,
    onIntent: (ConversationIntent) -> Unit,
    modifier: Modifier = Modifier,
) {
    Column(modifier = modifier.fillMaxSize().imePadding()) {
        ProjectBar(
            projects = state.projects,
            selectedId = state.selectedProjectId,
            onSelect = { onIntent(ConversationIntent.SelectProject(it)) },
        )
        MessageList(
            messages = state.messages,
            modifier = Modifier.weight(1f).fillMaxWidth(),
        )
        if (state.linkStatus == LinkStatus.Offline) {
            OfflineBanner()
        } else {
            state.error?.let { message ->
                ErrorBanner(
                    message = message,
                    onRetry = { onIntent(ConversationIntent.Retry) },
                )
            }
        }
        Composer(
            input = state.input,
            canSend = state.canSend,
            onIntent = onIntent,
        )
    }
}

@Composable
private fun MessageList(
    messages: List<ChatMessage>,
    modifier: Modifier = Modifier,
) {
    val listState = rememberLazyListState()
    LaunchedEffect(messages.size, messages.lastOrNull()?.content) {
        if (messages.isNotEmpty()) listState.animateScrollToItem(messages.lastIndex)
    }
    LazyColumn(
        state = listState,
        modifier = modifier,
        contentPadding = PaddingValues(16.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        items(messages) { message -> MessageBubble(message = message) }
    }
}

@Composable
private fun MessageBubble(message: ChatMessage) {
    val isUser = message.role == Role.User
    val bubbleColor =
        if (isUser) {
            MaterialTheme.colorScheme.primaryContainer
        } else {
            MaterialTheme.colorScheme.surfaceVariant
        }
    Column(
        modifier = Modifier.fillMaxWidth(),
        horizontalAlignment = if (isUser) Alignment.End else Alignment.Start,
    ) {
        Surface(color = bubbleColor, shape = MaterialTheme.shapes.medium) {
            Text(
                text = message.displayText(),
                modifier = Modifier.padding(horizontal = 12.dp, vertical = 8.dp),
            )
        }
    }
}

@Composable
private fun Composer(
    input: String,
    canSend: Boolean,
    onIntent: (ConversationIntent) -> Unit,
    modifier: Modifier = Modifier,
) {
    Row(
        modifier = modifier.fillMaxWidth().padding(8.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        OutlinedTextField(
            value = input,
            onValueChange = { onIntent(ConversationIntent.InputChanged(it)) },
            modifier = Modifier.weight(1f),
            placeholder = { Text(text = "Message SOTTO") },
        )
        Button(
            onClick = { onIntent(ConversationIntent.Send) },
            enabled = canSend,
        ) {
            Text(text = "Send")
        }
    }
}

@Composable
private fun ErrorBanner(
    message: String,
    onRetry: () -> Unit,
) {
    Surface(
        color = MaterialTheme.colorScheme.errorContainer,
        modifier = Modifier.fillMaxWidth(),
    ) {
        Row(
            modifier = Modifier.fillMaxWidth().padding(start = 16.dp, end = 8.dp, top = 4.dp, bottom = 4.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Text(text = message, modifier = Modifier.weight(1f).padding(vertical = 8.dp))
            TextButton(onClick = onRetry) { Text(text = "Retry") }
        }
    }
}

@Composable
private fun OfflineBanner() {
    Surface(
        color = MaterialTheme.colorScheme.surfaceVariant,
        modifier = Modifier.fillMaxWidth(),
    ) {
        Text(
            text = "Offline. Waiting for the link to your Mac.",
            modifier = Modifier.padding(horizontal = 16.dp, vertical = 8.dp),
        )
    }
}

/** Body text with a trailing caret while the assistant turn is still streaming. */
private fun ChatMessage.displayText(): String = if (isStreaming) "$content▌" else content
