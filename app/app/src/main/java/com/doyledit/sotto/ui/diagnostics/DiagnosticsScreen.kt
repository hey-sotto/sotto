// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.diagnostics

import android.content.ActivityNotFoundException
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.selection.toggleable
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Delete
import androidx.compose.material.icons.filled.Download
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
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
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.LifecycleResumeEffect
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewmodel.compose.viewModel
import com.doyledit.sotto.diagnostics.DiagnosticsEvent
import com.doyledit.sotto.diagnostics.DiagnosticsWords
import com.doyledit.sotto.diagnostics.LinkEvent
import com.doyledit.sotto.diagnostics.Summary
import com.doyledit.sotto.diagnostics.TurnEvent
import com.doyledit.sotto.ui.a11y.SpokenText
import com.doyledit.sotto.ui.a11y.announces
import com.doyledit.sotto.ui.a11y.decorative
import com.doyledit.sotto.ui.a11y.readsAs
import com.doyledit.sotto.ui.a11y.sottoHeading
import com.doyledit.sotto.ui.settings.SectionCard
import java.text.DateFormat
import java.util.Date

/**
 * The diagnostics screen: the on/off switch, the last-24-hours summary, the newest events, and
 * Export and Clear (issue #464). Everything on it comes from the phone's own log.
 *
 * It is one scrolling list, so at the largest font scale nothing is clipped and nothing scrolls
 * sideways: buttons are full width and stacked, and every row wraps.
 *
 * Arguments:
 *     onBack: Leave the screen.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun DiagnosticsScreen(
    onBack: () -> Unit,
    modifier: Modifier = Modifier,
    viewModel: DiagnosticsViewModel = viewModel(factory = DiagnosticsViewModel.factory(LocalContext.current)),
) {
    val state by viewModel.state.collectAsStateWithLifecycle()
    // The log has no change feed, so it is re-read each time the screen comes back.
    LifecycleResumeEffect(viewModel) {
        viewModel.refresh()
        onPauseOrDispose {}
    }
    val export = rememberExportFile(viewModel)
    LaunchedEffect(viewModel) {
        viewModel.effects.collect { effect ->
            when (effect) {
                is DiagnosticsEffect.ChooseExportFile ->
                    try {
                        export.launch(effect.fileName)
                    } catch (_: ActivityNotFoundException) {
                        // A managed profile can disable the document picker.
                        viewModel.noFilePicker()
                    }
            }
        }
    }
    val timeFormat = remember { DateFormat.getDateTimeInstance(DateFormat.SHORT, DateFormat.MEDIUM) }
    Scaffold(
        modifier = modifier,
        topBar = {
            TopAppBar(
                title = { Text("Diagnostics") },
                navigationIcon = {
                    IconButton(onClick = onBack) {
                        Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = SpokenText.BACK)
                    }
                },
            )
        },
    ) { innerPadding ->
        DiagnosticsList(state, viewModel, timeFormat, Modifier.padding(innerPadding))
    }
    ClearDialog(state.confirmingClear, onConfirm = viewModel::confirmClear, onDismiss = viewModel::dismissClear)
}

@Composable
private fun LoggingSwitch(
    enabled: Boolean,
    onChange: (Boolean) -> Unit,
) {
    val label = "Keep a diagnostics log"
    SectionCard("Log") {
        Row(
            modifier =
                Modifier
                    .fillMaxWidth()
                    .toggleable(value = enabled, role = Role.Switch, onValueChange = onChange),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Column(modifier = Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Text(label, style = MaterialTheme.typography.bodyLarge)
                Text(
                    DiagnosticsWords.STAYS_ON_PHONE,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            Spacer(Modifier.width(12.dp))
            // The row is the control; the switch only draws its state.
            Switch(checked = enabled, onCheckedChange = null)
        }
    }
}

@Composable
private fun EmptyState(enabled: Boolean) {
    SectionCard("Nothing logged yet") {
        Text(
            if (enabled) {
                "Link drops, wake near misses and turn timing will appear here as they happen."
            } else {
                "The log is paused, so nothing is being recorded. Turn it on to start."
            },
            style = MaterialTheme.typography.bodyMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
}

@Composable
private fun SummaryCard(summary: Summary) {
    SectionCard("Last 24 hours") {
        Column(
            modifier = Modifier.readsAs(SpokenText.Diagnostics.summary(summary)),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            SummaryLine("Link drops", summary.linkDrops24h.toString())
            summary.commonestFailure?.let { SummaryLine("Commonest cause", DiagnosticsWords.failure(it)) }
            SummaryLine("Wake near misses", summary.nearMisses24h.toString())
            SummaryLine("Turns", summary.turns24h.toString())
            val stages = SpokenText.Diagnostics.stageLines(summary.medianMillis, summary.slowestMillis)
            for ((label, median, slowest) in stages) {
                val value = "median ${DiagnosticsWords.duration(median)}, slowest ${DiagnosticsWords.duration(slowest)}"
                SummaryLine(label, value)
            }
        }
    }
}

@Composable
private fun SummaryLine(
    label: String,
    value: String,
) {
    Column {
        Text(label, style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.primary)
        Text(value, style = MaterialTheme.typography.bodyMedium)
    }
}

@Composable
private fun Actions(
    state: DiagnosticsUiState,
    viewModel: DiagnosticsViewModel,
) {
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        // Full width and stacked: side by side they would clip at the largest font scale.
        OutlinedButton(
            onClick = viewModel::export,
            enabled = state.loaded && !state.exporting,
            modifier = Modifier.fillMaxWidth(),
        ) {
            Icon(Icons.Filled.Download, contentDescription = null, modifier = Modifier.decorative())
            Text("  Export as text")
        }
        OutlinedButton(
            onClick = viewModel::askClear,
            enabled = state.loaded && state.rows.isNotEmpty(),
            modifier = Modifier.fillMaxWidth(),
        ) {
            Icon(Icons.Filled.Delete, contentDescription = null, modifier = Modifier.decorative())
            Text("  Clear log")
        }
        state.notice?.let { notice ->
            val text = noticeText(notice)
            Text(
                text,
                modifier = Modifier.announces(text),
                style = MaterialTheme.typography.bodySmall,
                color =
                    if (notice == ExportNotice.SAVED) {
                        MaterialTheme.colorScheme.primary
                    } else {
                        MaterialTheme.colorScheme.error
                    },
            )
        }
    }
}

@Composable
private fun EventRow(
    event: DiagnosticsEvent,
    whenText: String,
) {
    val failed = (event is LinkEvent && !event.ok) || (event is TurnEvent && !event.ok)
    Column(
        modifier = Modifier.fillMaxWidth().readsAs(SpokenText.Diagnostics.event(event, whenText)),
        verticalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        HorizontalDivider()
        Text(
            whenText,
            style = MaterialTheme.typography.labelMedium,
            color = if (failed) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.primary,
        )
        // No line cap: at the largest font scale a long row wraps instead of being cut.
        Text(DiagnosticsWords.describe(event, spoken = false), style = MaterialTheme.typography.bodyMedium)
    }
}

@Composable
private fun ClearDialog(
    showing: Boolean,
    onConfirm: () -> Unit,
    onDismiss: () -> Unit,
) {
    if (!showing) return
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Clear the log?") },
        text = { Text("This deletes every logged event from this phone. It cannot be undone.") },
        confirmButton = { TextButton(onClick = onConfirm) { Text("Clear", color = MaterialTheme.colorScheme.error) } },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
    )
}

private fun noticeText(notice: ExportNotice): String =
    when (notice) {
        ExportNotice.SAVED -> "Saved."
        ExportNotice.SAVE_FAILED -> "The file could not be written, so nothing was exported."
        ExportNotice.NO_FILE_PICKER -> "This phone has no file picker, so there is nowhere to save the export."
    }

@Composable
private fun DiagnosticsList(
    state: DiagnosticsUiState,
    viewModel: DiagnosticsViewModel,
    timeFormat: DateFormat,
    modifier: Modifier,
) {
    LazyColumn(
        modifier = modifier,
        contentPadding = PaddingValues(16.dp),
        verticalArrangement = Arrangement.spacedBy(16.dp),
    ) {
        item(key = "switch") { LoggingSwitch(state.enabled, viewModel::setEnabled) }
        if (state.isEmpty) {
            item(key = "empty") { EmptyState(state.enabled) }
        } else if (state.loaded) {
            item(key = "summary") { SummaryCard(state.summary) }
        }
        item(key = "actions") { Actions(state, viewModel) }
        if (state.rows.isNotEmpty()) {
            item(key = "heading") {
                Text(
                    "Events, newest first",
                    style = MaterialTheme.typography.titleMedium,
                    modifier = Modifier.sottoHeading(),
                )
            }
            items(state.rows, key = { it.key }) { row ->
                EventRow(row.event, timeFormat.format(Date(row.event.atMillis)))
            }
            if (state.hiddenCount > 0) {
                item(key = "more") {
                    Text(
                        DiagnosticsWords.olderNotShown(state.hiddenCount),
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
        }
    }
}
