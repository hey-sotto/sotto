// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.settings

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.defaultMinSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.selection.toggleable
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.unit.dp
import com.doyledit.sotto.ui.a11y.labelled
import com.doyledit.sotto.ui.a11y.sottoHeading

/** The 48 dp touch target floor for the notice button. */
private val MinTouchTarget = 48.dp

/**
 * The Mac speech recognition section: a one-time notice until acknowledged, then the toggle.
 * Text wraps at every font scale; nothing here ellipsizes.
 */
@Composable
internal fun MacTranscriptionSection(
    state: SettingsUiState,
    onToggle: (Boolean) -> Unit,
    onAcknowledge: () -> Unit,
) {
    SectionCard(MacTranscriptionWords.SECTION) {
        if (state.macNoticeVisible) MacTranscriptionNotice(onAcknowledge)
        MacTranscriptionToggle(state.macTranscription, onToggle)
    }
}

@Composable
private fun MacTranscriptionNotice(onAcknowledge: () -> Unit) {
    Surface(
        color = MaterialTheme.colorScheme.secondaryContainer,
        contentColor = MaterialTheme.colorScheme.onSecondaryContainer,
        shape = MaterialTheme.shapes.medium,
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(
                MacTranscriptionWords.NOTICE_TITLE,
                style = MaterialTheme.typography.titleSmall,
                modifier = Modifier.sottoHeading(),
            )
            Text(MacTranscriptionWords.NOTICE_BODY, style = MaterialTheme.typography.bodyMedium)
            Button(
                onClick = onAcknowledge,
                modifier =
                    Modifier
                        .defaultMinSize(minHeight = MinTouchTarget, minWidth = MinTouchTarget)
                        .labelled(MacTranscriptionWords.GOT_IT_DESCRIPTION),
            ) {
                Text(MacTranscriptionWords.GOT_IT)
            }
        }
    }
}

@Composable
private fun MacTranscriptionToggle(
    on: Boolean,
    onToggle: (Boolean) -> Unit,
) {
    Row(
        modifier =
            Modifier
                .fillMaxWidth()
                .defaultMinSize(minHeight = MinTouchTarget)
                .toggleable(value = on, role = Role.Switch, onValueChange = onToggle)
                // No state in the description: `toggleable` already exposes on/off, in the
                // system's own language, which a hardcoded English word would repeat.
                .labelled(MacTranscriptionWords.TOGGLE_DESCRIPTION),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(modifier = Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Text(MacTranscriptionWords.LABEL, style = MaterialTheme.typography.bodyLarge)
            Text(
                MacTranscriptionWords.SUPPORT,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        Spacer(Modifier.width(12.dp))
        // The row is the control; the switch only draws its state.
        Switch(checked = on, onCheckedChange = null)
    }
}
