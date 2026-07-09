// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.tools

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Circle
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.doyledit.sotto.tools.ConfirmationRequest
import com.doyledit.sotto.tools.ToolConfirmationIntent
import com.doyledit.sotto.tools.ToolConfirmationUiState
import com.doyledit.sotto.tools.control.Risk

/**
 * The per-use confirmation card for a high-risk tool (docs/specs/tools.md section 3.4,
 * design section 12). It is a distinct surface from the Tools screen: it appears only while
 * an invocation waits on the human, shows the plain-text summary the Mac sent, and offers
 * Approve or Deny. Nothing renders when [state] has no pending request.
 *
 * The card holds no decision timer of its own; the handler owns the 120 s budget and
 * dismisses the card by cancelling the confirmation, which clears [state]. A barge-in does
 * the same, so speaking over the assistant tears the card down.
 *
 * Arguments:
 *     state: The confirmation UI state; the card shows [ToolConfirmationUiState.pending].
 *     onIntent: The sink for Approve and Deny taps.
 *     modifier: The layout modifier applied to the card.
 */
@Composable
fun ToolConfirmationCard(
    state: ToolConfirmationUiState,
    onIntent: (ToolConfirmationIntent) -> Unit,
    modifier: Modifier = Modifier,
) {
    val request = state.pending ?: return
    Card(modifier = modifier.fillMaxWidth().padding(16.dp)) {
        Column(
            modifier = Modifier.padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                if (request.risk == Risk.HIGH) {
                    Icon(
                        Icons.Filled.Circle,
                        contentDescription = "high risk",
                        tint = MaterialTheme.colorScheme.error,
                        modifier = Modifier.size(10.dp).clip(CircleShape),
                    )
                }
                Text(
                    "Confirm ${request.tool}",
                    style = MaterialTheme.typography.titleMedium,
                )
            }
            Text(
                request.prompt,
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                maxLines = 4,
                overflow = TextOverflow.Ellipsis,
            )
            ConfirmationActions(request, onIntent)
        }
    }
}

@Composable
private fun ConfirmationActions(
    request: ConfirmationRequest,
    onIntent: (ToolConfirmationIntent) -> Unit,
) {
    Row(
        modifier = Modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.spacedBy(12.dp, Alignment.End),
    ) {
        OutlinedButton(onClick = { onIntent(ToolConfirmationIntent.Deny(request.invocationId)) }) {
            Text("Deny")
        }
        Button(onClick = { onIntent(ToolConfirmationIntent.Approve(request.invocationId)) }) {
            Text("Approve")
        }
    }
}
