// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import androidx.compose.foundation.layout.padding
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.doyledit.sotto.tools.ConfirmationRequest
import com.doyledit.sotto.tools.ToolConfirmationIntent
import com.doyledit.sotto.tools.ToolConfirmationUiState
import com.doyledit.sotto.ui.tools.ToolConfirmationCard

/** The affirmative button's label on the popup's card: what the action does, in one word. */
internal fun confirmationApproveLabel(tool: String): String =
    when (tool) {
        "send_sms" -> "Send"
        "place_call" -> "Call"
        else -> "Approve"
    }

/** What the wake popup shows above its orb: a pending confirmation and the permission banners. */
internal class PopupNotices(
    val confirmation: ConfirmationRequest? = null,
    val onConfirmation: (ToolConfirmationIntent) -> Unit = {},
    val contacts: PermissionPromptState? = null,
    val calls: PermissionPromptState? = null,
)

/** What the session lends the popup, since its own window can start no activity or permission dialog. */
class PopupLaunchers(
    val contactsPrompt: () -> Unit = {},
    val callPrompt: () -> Unit = {},
    val appSettings: () -> Unit = {},
)

/**
 * The notices above the orb. A text or call waiting on a yes gets the card with Send and Cancel,
 * drawn in this window (never a dialog), above the orb so the caption still reads.
 */
@Composable
internal fun PopupNoticeColumn(notices: PopupNotices) {
    notices.contacts?.let { PermissionBanner(it) }
    notices.calls?.let { PermissionBanner(it) }
    val confirmation = notices.confirmation ?: return
    ToolConfirmationCard(
        state = ToolConfirmationUiState(),
        onIntent = notices.onConfirmation,
        approveLabel = confirmationApproveLabel(confirmation.tool),
        request = confirmation,
        modifier = Modifier.padding(bottom = 8.dp),
    )
}
