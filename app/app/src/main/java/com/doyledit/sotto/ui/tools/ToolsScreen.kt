// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.tools

import android.app.Activity
import android.content.Context
import android.content.ContextWrapper
import android.content.Intent
import android.net.Uri
import android.provider.Settings
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.ActivityResultLauncher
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
import androidx.compose.material3.TextButton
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
import androidx.core.app.ActivityCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LifecycleEventEffect
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewmodel.compose.viewModel
import com.doyledit.sotto.assist.AssistantRoleSettings
import com.doyledit.sotto.tools.CatalogTool
import com.doyledit.sotto.tools.ShizukuGrantState
import com.doyledit.sotto.ui.a11y.SpokenText
import com.doyledit.sotto.ui.a11y.announces
import com.doyledit.sotto.ui.a11y.readsAs

/**
 * The tools-and-permissions control panel (design: one of the four core screens).
 * It lists every tool in the Mac's catalog (docs/specs/tools.md section 4.5), grouped by risk,
 * each with its permission state. Every tool is off by default (default-deny); toggling one on
 * is what makes it callable by the model. Each tool carries a dot in its risk tier colour
 * (teal, amber, coral). Toggles persist in the DataStore-backed policy store and are written
 * through to the Mac authority (section 4.1).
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
    // A grant made in system settings (notification access) lands while the app is away.
    LifecycleEventEffect(Lifecycle.Event.ON_RESUME) { listViewModel.onResume() }
    // Enabling a tool is what asks the OS for its grant: the toggle is the user's intent, and the
    // dialog is where that intent becomes a real capability the loop can report (tools.md 4.3).
    // The result only re-probes; a denial leaves the tool enabled but not callable, by design.
    val context = LocalContext.current
    val permissionLauncher = rememberPermissionLauncher(listViewModel)
    val openAssistantSettings: () -> Unit = { context.openAssistantSettings() }
    val onToggle: (CatalogTool, Boolean) -> Unit = { tool, on ->
        if (on && !listViewModel.canEnable(tool)) {
            // Texting is offered only to the default assistant: send the user to set it instead.
            openAssistantSettings()
        } else {
            listViewModel.setEnabled(tool.name, on)
            val permissions = if (on) listViewModel.permissionsFor(tool) else emptyList()
            if (permissions.isNotEmpty()) permissionLauncher.launch(permissions.toTypedArray())
        }
    }
    // A tool enabled before the app asked for its companion grant (contacts, for texting and
    // calling) never sees the enable-time dialog, so its row offers the grant itself.
    val onAllow: (CatalogTool) -> Unit = { allow(listViewModel.allowActionFor(it), permissionLauncher, context) }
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
                "sotto can only use what you switch on here. Everything is off by default.",
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            ContactsCard(list, onAllow = { allow(list.contactsAllowAction(), permissionLauncher, context) })
            ShizukuCard(viewModel)
            CatalogNotice(list, onRetry = listViewModel::refresh)
            for (group in list.groups) {
                ToolGroup(
                    group = group,
                    isEnabled = { it in enabled },
                    list = list,
                    onAllow = onAllow,
                    onOpenAssistantSettings = openAssistantSettings,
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
    val message = catalogNotice(list) ?: return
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

@Suppress("LongParameterList")
@Composable
private fun ToolGroup(
    group: ToolRiskGroup,
    isEnabled: (String) -> Boolean,
    list: ToolsListState,
    onAllow: (CatalogTool) -> Unit,
    onOpenAssistantSettings: () -> Unit,
    onToggle: (CatalogTool, Boolean) -> Unit,
) {
    val title = riskTitle(group.risk)
    Text(
        title,
        style = MaterialTheme.typography.labelMedium,
        color = MaterialTheme.colorScheme.primary,
        modifier = Modifier.padding(start = 4.dp, bottom = 6.dp).readsAs(title, heading = true),
    )
    Card(modifier = Modifier.fillMaxWidth()) {
        Column {
            group.tools.forEach { tool ->
                val unavailableNote = list.unavailableNoteOf(tool)
                val enabled = list.isOn(tool, isEnabled(tool.name))
                ToolRow(tool, enabled, list.statusOf(tool), unavailableNote) { onToggle(tool, it) }
                list.assistantNoteOf(tool)?.let { note ->
                    TextButton(
                        onClick = onOpenAssistantSettings,
                        modifier = Modifier.padding(start = 28.dp),
                    ) { Text(note) }
                }
                list.accessNoteOf(tool)?.takeIf { enabled }?.let { note ->
                    TextButton(
                        onClick = { onAllow(tool) },
                        modifier = Modifier.padding(start = 28.dp),
                    ) { Text(note) }
                }
            }
        }
    }
}

@Composable
private fun ToolRow(
    tool: CatalogTool,
    enabled: Boolean,
    status: String,
    unavailableNote: String?,
    onToggle: (Boolean) -> Unit,
) {
    val spoken =
        listOfNotNull(SpokenText.tool(tool.displayName, tool.risk), tool.description, status, unavailableNote)
            .joinToString(", ")
    // One row, one reader stop: the risk dot, the name, the grant it costs, and the switch all
    // describe a single decision. Toggling the row is how a screen reader flips it, so the
    // toggle lives on the row and the switch itself is left out of the traversal.
    Row(
        modifier =
            Modifier
                .fillMaxWidth()
                .then(
                    // A tool the Mac withholds is shown off and cannot be flipped; its stored toggle stays.
                    if (unavailableNote == null) {
                        Modifier.toggleable(value = enabled, role = Role.Switch, onValueChange = onToggle)
                    } else {
                        Modifier
                    },
                )
                .padding(horizontal = 16.dp, vertical = 12.dp)
                // No stateDescription: `toggleable` already exposes the on/off state, in the
                // system's own language, which a hardcoded English pair would override.
                .semantics(mergeDescendants = true) {
                    contentDescription =
                        spoken
                },
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Icon(
            Icons.Filled.Circle,
            // Restated in words by the row's own description ("high risk"); a bare colour stop
            // would only repeat it, and the dot has no meaning apart from the tool it marks.
            contentDescription = null,
            tint = riskColor(tool.risk),
            modifier = Modifier.size(8.dp).clip(CircleShape),
        )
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
            unavailableNote?.let {
                Text(
                    it,
                    style = MaterialTheme.typography.labelMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
        Switch(checked = enabled, onCheckedChange = null, enabled = unavailableNote == null)
    }
}

private tailrec fun Context.findActivity(): Activity? =
    when (this) {
        is Activity -> this
        is ContextWrapper -> baseContext.findActivity()
        else -> null
    }

private fun allow(
    action: AllowAction?,
    launcher: ActivityResultLauncher<Array<String>>,
    context: Context,
) {
    when (action) {
        is AllowAction.Request -> launcher.launch(action.permissions.toTypedArray())
        AllowAction.OpenSettings -> context.openAppSettings()
        null -> Unit
    }
}

private fun Context.openAssistantSettings() {
    val intent = AssistantRoleSettings.requestIntent().addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
    runCatching { startActivity(intent) }
}

private fun Context.openAppSettings() {
    val intent =
        Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.fromParts("package", packageName, null))
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
    startActivity(intent)
}

/**
 * The launcher for a tool's runtime permissions. A denial with no rationale left to show is the
 * "don't ask again" state: the system answers a later request instantly, so the result reports it
 * and the row sends the owner to settings instead.
 */
@Composable
private fun rememberPermissionLauncher(viewModel: ToolsListViewModel) =
    LocalContext.current.let { context ->
        rememberLauncherForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) { results ->
            val activity = context.findActivity()
            val blocked =
                results.filterValues { !it }.keys
                    .filter { activity != null && !ActivityCompat.shouldShowRequestPermissionRationale(activity, it) }
            viewModel.onPermissionResult(blocked)
        }
    }
