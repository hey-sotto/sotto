// SPDX-License-Identifier: AGPL-3.0-only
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
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.doyledit.sotto.tools.ConfirmationRequest
import com.doyledit.sotto.tools.ToolConfirmationController
import com.doyledit.sotto.tools.ToolConfirmationIntent
import com.doyledit.sotto.tools.ToolConfirmationUiState
import com.doyledit.sotto.tools.ToolLoop
import com.doyledit.sotto.tools.control.Risk

/**
 * The confirmation card over the tool loop's process-wide [ToolConfirmationController], the one
 * the background tool loop suspends on, so a tap here resolves the invocation the Mac is waiting
 * for. The conversation screen hosts it (and the waiting-confirmation notification opens the app
 * onto it); in-app voice mode draws it too, over itself, for when the mic is muted and the
 * confirmation falls back from spoken to tapped. Nothing renders while no card is pending.
 *
 * Arguments:
 *     modifier: The layout modifier applied to the card.
 */
@Composable
fun ToolConfirmationHost(modifier: Modifier = Modifier) {
    val context = LocalContext.current
    val controller = remember(context) { ToolLoop.getInstance(context).confirmation }
    val state by controller.state.collectAsStateWithLifecycle()
    ToolConfirmationCard(state = state, onIntent = controller::onIntent, modifier = modifier)
}

/**
 * The per-use confirmation card for a high-risk tool (docs/specs/tools.md section 3.4,
 * design section 12), hosted on the conversation screen. It is a distinct surface from the
 * Tools screen: it appears only while an invocation waits on the human and no voice session is
 * asking it out loud, names who a text or call reaches (the contact the phone resolved, with
 * the number) and the message itself, and offers Approve or Cancel. Nothing renders when
 * [state] has no pending request.
 *
 * The card holds no decision timer of its own; the handler owns the 120 s budget and
 * dismisses the card by cancelling the confirmation, which clears [state]. A barge-in does
 * the same, so speaking over the assistant tears the card down.
 *
 * Arguments:
 *     state: The confirmation UI state; the card shows [ToolConfirmationUiState.pending].
 *     onIntent: The sink for Approve and Deny taps.
 *     modifier: The layout modifier applied to the card.
 *     approveLabel: The affirmative button's text; null reads "Approve".
 *     request: The request to show; defaults to the pending one (the wake popup passes the one
 *         being asked aloud too).
 */
@Composable
fun ToolConfirmationCard(
    state: ToolConfirmationUiState,
    onIntent: (ToolConfirmationIntent) -> Unit,
    modifier: Modifier = Modifier,
    approveLabel: String? = null,
    request: ConfirmationRequest? = state.pending,
) {
    request ?: return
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
                    confirmationTitle(request.tool),
                    style = MaterialTheme.typography.titleMedium,
                )
            }
            request.recipient?.let { recipient ->
                Text(
                    "To $recipient",
                    style = MaterialTheme.typography.bodyLarge,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                )
            }
            Text(
                request.arguments["body"]?.takeIf { request.tool == SEND_SMS } ?: request.prompt,
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                maxLines = 6,
                overflow = TextOverflow.Ellipsis,
            )
            ConfirmationActions(request, approveLabel ?: "Approve", onIntent)
        }
    }
}

@Composable
private fun ConfirmationActions(
    request: ConfirmationRequest,
    approveLabel: String,
    onIntent: (ToolConfirmationIntent) -> Unit,
) {
    Row(
        modifier = Modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.spacedBy(12.dp, Alignment.End),
    ) {
        OutlinedButton(onClick = { onIntent(ToolConfirmationIntent.Deny(request.invocationId)) }) {
            Text("Cancel")
        }
        Button(onClick = { onIntent(ToolConfirmationIntent.Approve(request.invocationId)) }) {
            Text(approveLabel)
        }
    }
}

/** The card's heading: what the action is, in words, for the two tools that reach a person. */
internal fun confirmationTitle(tool: String): String =
    when (tool) {
        SEND_SMS -> "Send this text?"
        "place_call" -> "Place this call?"
        else -> "Confirm $tool"
    }

private const val SEND_SMS = "send_sms"
