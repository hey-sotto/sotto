// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.tools

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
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
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewmodel.compose.viewModel
import com.doyledit.sotto.tools.ShizukuGrantState

/** One device capability the model may be granted, grouped and risk-tiered per tools.md. */
private data class ToolInfo(val name: String, val detail: String, val sensitive: Boolean)

private val TOOL_GROUPS =
    listOf(
        "Communication" to
            listOf(
                ToolInfo("Send SMS", "permission: SMS", sensitive = true),
                ToolInfo("Read notifications", "notification listener", sensitive = true),
                ToolInfo("Place calls", "permission: phone", sensitive = true),
            ),
        "Time & calendar" to
            listOf(
                ToolInfo("Alarms & timers", "AlarmManager", sensitive = false),
                ToolInfo("Calendar read / write", "permission: calendar", sensitive = false),
            ),
        "Device · via Shizuku" to
            listOf(
                ToolInfo("Toggle settings", "ADB-level, Shizuku", sensitive = true),
                ToolInfo("Location", "permission: fine location", sensitive = true),
            ),
    )

/**
 * The tools-and-permissions control panel (design: one of the four core screens).
 * Every capability is off by default (default-deny, tools.md); toggling one on is
 * what makes it callable by the model. Sensitive capabilities are marked in coral.
 * Toggles are local for now until the tool policy store is wired.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ToolsScreen(
    onBack: () -> Unit,
    modifier: Modifier = Modifier,
    viewModel: ToolsViewModel = viewModel(),
) {
    val enabled = remember { mutableStateMapOf<String, Boolean>() }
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
                    isEnabled = { enabled[it] == true },
                    onToggle = { name, on -> enabled[name] = on },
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
        modifier = Modifier.padding(start = 4.dp, bottom = 6.dp),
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
                Text(
                    it,
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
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
        modifier = Modifier.padding(start = 4.dp, bottom = 6.dp),
    )
    Card(modifier = Modifier.fillMaxWidth()) {
        Column {
            tools.forEach { tool -> ToolRow(tool, isEnabled(tool.name)) { onToggle(tool.name, it) } }
        }
    }
}

@Composable
private fun ToolRow(
    tool: ToolInfo,
    enabled: Boolean,
    onToggle: (Boolean) -> Unit,
) {
    Row(
        modifier =
            Modifier
                .fillMaxWidth()
                .padding(horizontal = 16.dp, vertical = 12.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        if (tool.sensitive) {
            Icon(
                Icons.Filled.Circle,
                contentDescription = "sensitive",
                tint = MaterialTheme.colorScheme.error,
                modifier = Modifier.size(8.dp).clip(CircleShape),
            )
        }
        Column(modifier = Modifier.weight(1f)) {
            Text(tool.name, style = MaterialTheme.typography.bodyLarge)
            Text(
                tool.detail,
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        Switch(checked = enabled, onCheckedChange = onToggle)
    }
}
