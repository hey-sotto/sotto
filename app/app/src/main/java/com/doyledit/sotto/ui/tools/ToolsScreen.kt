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
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewmodel.compose.viewModel
import com.doyledit.sotto.tools.CatalogTool
import com.doyledit.sotto.tools.ShizukuGrantState
import com.doyledit.sotto.tools.control.Risk
import com.doyledit.sotto.ui.a11y.SpokenText
import com.doyledit.sotto.ui.a11y.announces
import com.doyledit.sotto.ui.a11y.readsAs

/**
 * How a group title reads out loud. The middle dot is a visual separator; spoken literally it
 * becomes the words "middle dot" in the middle of the heading.
 */
private fun spokenGroupTitle(title: String): String = title.replace(" · ", ", ")

/** The heading of a risk tier's group. */
private fun riskTitle(risk: Risk): String =
    when (risk) {
        Risk.LOW -> "Low risk"
        Risk.MEDIUM -> "Medium risk"
        Risk.HIGH -> "High risk"
    }

/** A tool above the lowest tier carries the coral marker (a high-risk one asks every time). */
private fun CatalogTool.sensitive(): Boolean = risk != Risk.LOW

/**
 * The tools-and-permissions control panel (design: one of the four core screens).
 * It lists every tool in the Mac's catalog (docs/specs/tools.md section 4.5), grouped by risk,
 * each with its permission state. Every tool is off by default (default-deny); toggling one on
 * is what makes it callable by the model. Sensitive tools are marked in coral. Toggles persist
 * in the DataStore-backed policy store and are written through to the Mac authority
 * (section 4.1).
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ToolsScreen(
    onBack: () -> Unit,
    modifier: Modifier = Modifier,
    viewModel: ToolsViewModel = viewModel(),
    listViewModel: ToolsListViewModel = viewModel(factory = ToolsListViewModel.factory(LocalContext.current)),
) {
    val enabled by listViewModel.enabledTools.collectAsStateWithLifecycle()
    val list by listViewModel.state.collectAsStateWithLifecycle()
    // Enabling a tool is what asks the OS for its grant: the toggle is the user's intent, and the
    // dialog is where that intent becomes a real capability the loop can report (tools.md 4.3).
    // The result only re-probes; a denial leaves the tool enabled but not callable, by design.
    val permissionLauncher =
        rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) {
            listViewModel.onPermissionResult()
        }
    val onToggle: (CatalogTool, Boolean) -> Unit = { tool, on ->
        listViewModel.setEnabled(tool.name, on)
        if (on) listViewModel.permissionFor(tool)?.let(permissionLauncher::launch)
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
            CatalogNotice(list, onRetry = listViewModel::refresh)
            for (group in list.groups) {
                ToolGroup(
                    title = riskTitle(group.risk),
                    tools = group.tools,
                    isEnabled = { it in enabled },
                    statusOf = list::statusOf,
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

/** Says why the list is short or stale: loading, an unreachable Mac, or an older copy. */
@Composable
private fun CatalogNotice(
    list: ToolsListState,
    onRetry: () -> Unit,
) {
    val message =
        when {
            list.loading && list.tools.isEmpty() -> "Loading the tool list from your Mac."
            list.error != null && list.tools.isEmpty() -> list.error
            list.fromCache -> "Your Mac is out of reach. This is the list it last sent."
            else -> null
        } ?: return
    Row(
        modifier = Modifier.fillMaxWidth(),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Text(
            message,
            style = MaterialTheme.typography.bodyMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            // The list arrives (or fails to) well after the screen opened, away from the
            // reader's focus, so the notice announces itself.
            modifier = Modifier.weight(1f).announces(message),
        )
        if (!list.loading) OutlinedButton(onClick = onRetry) { Text("Retry") }
    }
}

@Composable
private fun ToolGroup(
    title: String,
    tools: List<CatalogTool>,
    isEnabled: (String) -> Boolean,
    statusOf: (CatalogTool) -> String,
    onToggle: (CatalogTool, Boolean) -> Unit,
) {
    Text(
        title,
        style = MaterialTheme.typography.labelMedium,
        color = MaterialTheme.colorScheme.primary,
        modifier = Modifier.padding(start = 4.dp, bottom = 6.dp).readsAs(spokenGroupTitle(title), heading = true),
    )
    Card(modifier = Modifier.fillMaxWidth()) {
        Column {
            tools.forEach { tool -> ToolRow(tool, isEnabled(tool.name), statusOf(tool)) { onToggle(tool, it) } }
        }
    }
}

@Composable
private fun ToolRow(
    tool: CatalogTool,
    enabled: Boolean,
    status: String,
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
                    contentDescription =
                        SpokenText.tool(tool.displayName, tool.sensitive()) + ", " + tool.description + ", " + status
                },
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        if (tool.sensitive()) {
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
            Text(tool.displayName, style = MaterialTheme.typography.bodyLarge)
            Text(
                tool.description,
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            Text(
                status,
                style = MaterialTheme.typography.labelMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        Switch(checked = enabled, onCheckedChange = null)
    }
}
