// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.tools

import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Circle
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewmodel.compose.viewModel
import com.doyledit.sotto.tools.ShizukuGrantState
import com.doyledit.sotto.ui.a11y.SpokenText
import com.doyledit.sotto.ui.a11y.announces
import com.doyledit.sotto.ui.a11y.readsAs

/**
 * How a group title reads out loud. The middle dot is a visual separator; spoken literally it
 * becomes the words "middle dot" in the middle of the heading.
 */
private fun spokenGroupTitle(title: String): String = title.replace(" · ", ", ")

/**
 * One tool the model may be granted, grouped and risk-tiered per tools.md. [id] is the
 * canonical registry `name` (tools.md section 6), which is what the policy store persists
 * and writes through, so a toggle here maps to exactly one registry tool.
 */
private data class ToolInfo(
    val id: String,
    val label: String,
    val detail: String,
    val sensitive: Boolean,
)

private val TOOL_GROUPS =
    listOf(
        "Communication" to
            listOf(
                ToolInfo("send_sms", "Send SMS", "permission: SMS", sensitive = true),
                ToolInfo("read_notifications", "Read notifications", "notification listener", sensitive = true),
                ToolInfo("place_call", "Place calls", "permission: phone", sensitive = true),
            ),
        "Time & calendar" to
            listOf(
                ToolInfo("set_timer", "Set a timer", "AlarmManager", sensitive = false),
                ToolInfo("set_alarm", "Set an alarm", "AlarmManager", sensitive = false),
                ToolInfo("calendar_read", "Read calendar", "permission: calendar", sensitive = false),
                ToolInfo("calendar_write", "Write calendar", "permission: calendar", sensitive = false),
            ),
        "Device · via Shizuku" to
            listOf(
                ToolInfo("toggle_setting", "Toggle settings", "ADB-level, Shizuku", sensitive = true),
                ToolInfo("set_location_mode", "Location", "ADB-level, Shizuku", sensitive = true),
            ),
    )

/**
 * The tools-and-permissions control panel (design: one of the four core screens).
 * Every capability is off by default (default-deny, tools.md); toggling one on is
 * what makes it callable by the model. Sensitive capabilities are marked in coral.
 * Toggles persist in the DataStore-backed policy store and are written through to the
 * Mac authority (docs/specs/tools.md section 4.1).
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ToolsScreen(
    onBack: () -> Unit,
    modifier: Modifier = Modifier,
    viewModel: ToolsViewModel = viewModel(),
) {
    val enabled by viewModel.enabledTools.collectAsStateWithLifecycle()
    // Enabling a tool is what asks the OS for its grant: the toggle is the user's intent, and the
    // dialog is where that intent becomes a real capability the loop can report (tools.md 4.3).
    // The result only re-probes; a denial leaves the tool enabled but not callable, by design.
    val permissionLauncher =
        rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) {
            viewModel.onPermissionResult()
        }
    val onToggle: (String, Boolean) -> Unit = { tool, on ->
        viewModel.setEnabled(tool, on)
        if (on) viewModel.permissionFor(tool)?.let(permissionLauncher::launch)
    }
    Scaffold(
        modifier = modifier,
        topBar = {
            TopAppBar(
                title = { Text("Tools & permissions") },
                navigationIcon = {
                    IconButton(onClick = onBack) {
                        Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Back")
                    }
                },
            )
        },
    ) { innerPadding ->
        Column(
            modifier =
                Modifier
                    .padding(innerPadding)
                    .verticalScroll(rememberScrollState())
                    .padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(20.dp),
        ) {
            Text(
                "SOTTO can only use what you switch on here. Everything is off by default.",
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            ShizukuCard(viewModel)
            for ((group, tools) in TOOL_GROUPS) {
                ToolGroup(
                    title = group,
                    tools = tools,
                    isEnabled = { it in enabled },
                    onToggle = onToggle,
                )
            }
        }
    }
}

/**
 * The live Shizuku (elevated) panel: the current grant state, the explicit grant request, and
 * a self-test that runs one real elevated action through the gate (docs/specs/tools.md 6.2).
 */
@Composable
private fun ShizukuCard(viewModel: ToolsViewModel) {
    val grantState by viewModel.grantState.collectAsStateWithLifecycle()
    val result by viewModel.result.collectAsStateWithLifecycle()
    val busy by viewModel.busy.collectAsStateWithLifecycle()

    Text(
        "Elevated · via Shizuku",
        style = MaterialTheme.typography.labelMedium,
        color = MaterialTheme.colorScheme.primary,
        // The middle dot is punctuation, not a word; spelled out it reads as "middle dot".
        modifier = Modifier.padding(start = 4.dp, bottom = 6.dp).readsAs("Elevated, via Shizuku", heading = true),
    )
    Card(modifier = Modifier.fillMaxWidth()) {
        Column(
            modifier = Modifier.padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            val (label, tint) =
                when (grantState) {
                    ShizukuGrantState.Granted -> "Granted" to MaterialTheme.colorScheme.primary
                    ShizukuGrantState.NotGranted -> "Not granted" to MaterialTheme.colorScheme.error
                    ShizukuGrantState.Unavailable ->
                        "Unavailable (Shizuku not running)" to MaterialTheme.colorScheme.onSurfaceVariant
                }
            Text("Status: $label", style = MaterialTheme.typography.bodyLarge, color = tint)
            Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                Button(
                    onClick = viewModel::requestGrant,
                    enabled = !busy && grantState != ShizukuGrantState.Unavailable,
                ) {
                    Text("Request grant")
                }
                OutlinedButton(onClick = viewModel::runElevatedTest, enabled = !busy) {
                    Text("Run elevated test")
                }
            }
            result?.let {
                // The outcome of the self-test lands well after the button was pressed and
                // nowhere near the reader's focus, so it announces itself.
                Text(
                    it,
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.announces(it),
                )
            }
        }
    }
}

@Composable
private fun ToolGroup(
    title: String,
    tools: List<ToolInfo>,
    isEnabled: (String) -> Boolean,
    onToggle: (String, Boolean) -> Unit,
) {
    Text(
        title,
        style = MaterialTheme.typography.labelMedium,
        color = MaterialTheme.colorScheme.primary,
        modifier = Modifier.padding(start = 4.dp, bottom = 6.dp).readsAs(spokenGroupTitle(title), heading = true),
    )
    Card(modifier = Modifier.fillMaxWidth()) {
        Column {
            tools.forEach { tool -> ToolRow(tool, isEnabled(tool.id)) { onToggle(tool.id, it) } }
        }
    }
}

@Composable
private fun ToolRow(
    tool: ToolInfo,
    enabled: Boolean,
    onToggle: (Boolean) -> Unit,
) {
    // One row, one reader stop: the coral dot, the name, the grant it costs, and the switch all
    // describe a single decision. Toggling the row is how a screen reader flips it, so the
    // toggle lives on the row and the switch itself is left out of the traversal.
    Row(
        modifier =
            Modifier
                .fillMaxWidth()
                .toggleable(value = enabled, role = Role.Switch, onValueChange = onToggle)
                .padding(horizontal = 16.dp, vertical = 12.dp)
                // No stateDescription: `toggleable` already exposes the on/off state, in the
                // system's own language, which a hardcoded English pair would override.
                .semantics(mergeDescendants = true) {
                    contentDescription = SpokenText.tool(tool.label, tool.sensitive) + ", " + tool.detail
                },
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        if (tool.sensitive) {
            Icon(
                Icons.Filled.Circle,
                // Restated in the row's own description; a bare "sensitive" stop would only
                // repeat it, and the dot has no meaning apart from the tool it marks.
                contentDescription = null,
                tint = MaterialTheme.colorScheme.error,
                modifier = Modifier.size(8.dp).clip(CircleShape),
            )
        }
        Column(modifier = Modifier.weight(1f)) {
            Text(tool.label, style = MaterialTheme.typography.bodyLarge)
            Text(
                tool.detail,
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        Switch(checked = enabled, onCheckedChange = null)
    }
}
