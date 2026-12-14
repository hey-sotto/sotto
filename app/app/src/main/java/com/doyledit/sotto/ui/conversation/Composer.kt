// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import androidx.compose.animation.animateContentSize
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.Send
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextField
import androidx.compose.material3.TextFieldDefaults
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.unit.dp
import com.doyledit.sotto.chat.ConversationIntent
import com.doyledit.sotto.chat.ConversationUiState

private const val MAX_DRAFT_LINES = 6

/**
 * The message composer: one rounded pill holding the field and its actions. Dictation replaces
 * the whole pill with the dictation bar while it listens.
 */
@Composable
internal fun Composer(
    state: ConversationUiState,
    voice: VoiceControls,
    onEnterVoiceMode: () -> Unit,
    onIntent: (ConversationIntent) -> Unit,
) {
    // While dictating, the whole composer becomes the cancel / waveform / confirm row.
    if (voice.isListening) {
        DictationBar(voice)
        return
    }
    var focused by remember { mutableStateOf(false) }
    val layout = ComposerLayout.of(hasText = state.input.isNotEmpty(), focused = focused, thinkOn = state.thinkNext)
    val expanded = layout == ComposerLayout.Expanded
    Surface(
        shape = RoundedCornerShape(28.dp),
        color = MaterialTheme.colorScheme.surfaceContainerHigh,
        modifier = Modifier.fillMaxWidth().padding(horizontal = 8.dp, vertical = 8.dp),
    ) {
        val bottom = if (expanded) 4.dp else 0.dp
        Column(modifier = Modifier.animateContentSize().padding(start = 4.dp, end = 4.dp, bottom = bottom)) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                TextField(
                    value = state.input,
                    onValueChange = { onIntent(ConversationIntent.InputChanged(it)) },
                    modifier = Modifier.weight(1f).onFocusChanged { focused = it.isFocused },
                    placeholder = { Text(text = "Message sotto") },
                    maxLines = MAX_DRAFT_LINES,
                    colors = pillFieldColors(),
                )
                if (!expanded) ComposerActions(state, voice, onEnterVoiceMode, onIntent)
            }
            if (expanded) {
                Row(
                    modifier = Modifier.fillMaxWidth().padding(start = 8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(4.dp),
                ) {
                    ThinkToggle(
                        on = state.thinkNext,
                        enabled = state.canThink,
                        onClick = { onIntent(ConversationIntent.ToggleThink) },
                    )
                    Row(
                        modifier = Modifier.weight(1f),
                        horizontalArrangement = Arrangement.spacedBy(4.dp, Alignment.End),
                        verticalAlignment = Alignment.CenterVertically,
                    ) { ComposerActions(state, voice, onEnterVoiceMode, onIntent) }
                }
            }
        }
    }
}

@Composable
private fun pillFieldColors() =
    TextFieldDefaults.colors(
        focusedContainerColor = Color.Transparent,
        unfocusedContainerColor = Color.Transparent,
        disabledContainerColor = Color.Transparent,
        focusedIndicatorColor = Color.Transparent,
        unfocusedIndicatorColor = Color.Transparent,
        disabledIndicatorColor = Color.Transparent,
        errorIndicatorColor = Color.Transparent,
    )

/** The mic and, beside it, Send for a draft or voice mode for an empty one. */
@Composable
private fun ComposerActions(
    state: ConversationUiState,
    voice: VoiceControls,
    onEnterVoiceMode: () -> Unit,
    onIntent: (ConversationIntent) -> Unit,
) {
    MicButton(voice)
    // Empty draft: offer voice mode (like Claude); with text, a round Send matching the mic.
    if (state.canSend) {
        RoundIconButton(
            icon = Icons.AutoMirrored.Filled.Send,
            description = "Send",
            container = MaterialTheme.colorScheme.primary,
            content = MaterialTheme.colorScheme.onPrimary,
            onClick = { onIntent(ConversationIntent.Send()) },
        )
    } else {
        VoiceModeButton(onClick = onEnterVoiceMode)
    }
}
