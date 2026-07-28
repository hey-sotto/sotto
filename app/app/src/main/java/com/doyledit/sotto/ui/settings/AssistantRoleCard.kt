// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.settings

import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.RecordVoiceOver
import androidx.compose.material3.Card
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.LifecycleResumeEffect
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.doyledit.sotto.assist.AssistantRoleController
import com.doyledit.sotto.assist.AssistantRoleSettings
import com.doyledit.sotto.assist.AssistantRoleStatus

/**
 * The assistant-role section of settings (issue #289): where the role stands, and the one
 * button that asks for it. Holding the role is what makes the assist gesture (a long-press of
 * home, the power-button gesture) open Sotto from anywhere, lets the wake-word service bring
 * the app up from the background, and lets spoken replies route as assistant audio.
 *
 * The role is granted outside the app (the assistant is picked in system settings, since the
 * platform does not let an app request this role from a dialog), so the status is re-read on
 * every resume: the user leaves, chooses, and comes back, and Android announces nothing when
 * the role moves.
 *
 * Arguments:
 *     modifier: The layout modifier applied to the section.
 */
@Composable
internal fun AssistantRoleCard(modifier: Modifier = Modifier) {
    val context = LocalContext.current
    val controller = remember(context) { AssistantRoleController.forContext(context) }
    val status by controller.status.collectAsStateWithLifecycle()
    LifecycleResumeEffect(controller) {
        controller.refresh()
        onPauseOrDispose { }
    }
    // The settings screen reports no useful result of its own, so the resume refresh above is
    // what the card actually reads once the user comes back.
    val request =
        rememberLauncherForActivityResult(ActivityResultContracts.StartActivityForResult()) {
            controller.refresh()
        }
    Column(modifier = modifier, verticalArrangement = Arrangement.spacedBy(16.dp)) {
        Text("Assistant role", style = MaterialTheme.typography.titleMedium)
        Card(modifier = Modifier.fillMaxWidth()) {
            Column(
                modifier = Modifier.padding(16.dp),
                verticalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                Text(
                    statusLabel(status),
                    style = MaterialTheme.typography.labelMedium,
                    color = MaterialTheme.colorScheme.primary,
                )
                Text(statusDetail(status), style = MaterialTheme.typography.bodyMedium)
            }
        }
        if (status == AssistantRoleStatus.AVAILABLE) {
            OutlinedButton(
                // A phone with no assistant picker (a stripped build) would throw out of the
                // click rather than open anything, so the miss is swallowed: the card already
                // says what the role is for, and there is nowhere else to send the user.
                onClick = { runCatching { request.launch(AssistantRoleSettings.requestIntent()) } },
                modifier = Modifier.fillMaxWidth(),
            ) {
                Icon(Icons.Filled.RecordVoiceOver, contentDescription = null)
                Text("  Choose Sotto in system settings")
            }
        }
    }
}

private fun statusLabel(status: AssistantRoleStatus): String =
    when (status) {
        AssistantRoleStatus.HELD -> "Sotto is your assistant"
        AssistantRoleStatus.AVAILABLE -> "Another app is your assistant"
        AssistantRoleStatus.UNSUPPORTED -> "Unavailable on this device"
    }

private fun statusDetail(status: AssistantRoleStatus): String =
    when (status) {
        AssistantRoleStatus.HELD ->
            "The assist gesture opens Sotto, and spoken replies play as assistant audio."
        AssistantRoleStatus.AVAILABLE ->
            "Pick Sotto as the digital assistant in system settings. Until then, reach it from " +
                "this app, and expect “Hey Sotto” to work only while Sotto is already on screen."
        AssistantRoleStatus.UNSUPPORTED ->
            "This device offers no assistant role, so Sotto opens from the app itself."
    }
