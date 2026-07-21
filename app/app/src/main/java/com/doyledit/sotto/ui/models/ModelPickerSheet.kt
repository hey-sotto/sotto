// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.models

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Check
import androidx.compose.material3.Icon
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.doyledit.sotto.models.InstalledModel
import com.doyledit.sotto.models.ModelPickerIntent
import com.doyledit.sotto.models.ModelPickerUiState

/**
 * The model picker's sheet content (issue #226): the "Auto" choice, every model installed
 * on the mini, and a row to download a new one.
 *
 * Picking a model both switches every turn to it and pins it resident, so the row marks
 * which models are currently loaded. "Auto" restores the fast/quality tier routing. The
 * composable is a pure function of [state]; every action leaves through [onIntent].
 */
@Composable
fun ModelPickerSheet(
    state: ModelPickerUiState,
    onIntent: (ModelPickerIntent) -> Unit,
    modifier: Modifier = Modifier,
) {
    Column(
        modifier =
            modifier
                .fillMaxWidth()
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 20.dp, vertical = 8.dp),
    ) {
        Text("Model", style = MaterialTheme.typography.titleLarge)
        state.error?.let {
            Text(
                it,
                color = MaterialTheme.colorScheme.error,
                style = MaterialTheme.typography.bodyMedium,
                modifier = Modifier.padding(top = 8.dp),
            )
        }
        ModelRow(
            label = ModelPickerUiState.AUTO_LABEL,
            detail = "Route each turn to the fast or quality tier",
            selected = state.activeModel == null,
            onSelect = { onIntent(ModelPickerIntent.SelectActive(null)) },
        )
        state.installed.forEach { model ->
            ModelRow(
                label = model.name,
                detail = modelDetail(model, resident = state.isLoaded(model.name)),
                selected = state.activeModel == model.name,
                onSelect = { onIntent(ModelPickerIntent.SelectActive(model.name)) },
            )
        }
        DownloadSection(state = state, onIntent = onIntent)
    }
}

/** One selectable model (or "Auto"), checked when it is the active pick. */
@Composable
private fun ModelRow(
    label: String,
    detail: String,
    selected: Boolean,
    onSelect: () -> Unit,
) {
    Row(
        verticalAlignment = Alignment.CenterVertically,
        modifier =
            Modifier
                .fillMaxWidth()
                .selectable(selected = selected, onClick = onSelect)
                .padding(vertical = 12.dp),
    ) {
        Column(modifier = Modifier.weight(1f)) {
            Text(label, style = MaterialTheme.typography.bodyLarge, maxLines = 1, overflow = TextOverflow.Ellipsis)
            Text(
                detail,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        if (selected) {
            Icon(
                Icons.Filled.Check,
                contentDescription = "Active model",
                tint = MaterialTheme.colorScheme.primary,
            )
        }
    }
}

/** Enter a tag to pull, and watch a running download's progress. */
@Composable
private fun DownloadSection(
    state: ModelPickerUiState,
    onIntent: (ModelPickerIntent) -> Unit,
) {
    val download = state.download
    if (download != null) {
        Column(modifier = Modifier.fillMaxWidth().padding(top = 16.dp)) {
            Text(
                "Downloading ${download.model}",
                style = MaterialTheme.typography.bodyMedium,
            )
            val fraction = download.fraction
            // A null fraction means the backend has not reported a total yet (manifest and
            // digest phases), so the bar spins rather than claiming zero progress.
            if (fraction == null) {
                LinearProgressIndicator(modifier = Modifier.fillMaxWidth().padding(top = 8.dp))
            } else {
                LinearProgressIndicator(
                    progress = { fraction },
                    modifier = Modifier.fillMaxWidth().padding(top = 8.dp),
                )
            }
            Text(
                download.status,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        return
    }
    var tag by remember { mutableStateOf("") }
    Row(
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
        modifier = Modifier.fillMaxWidth().padding(top = 16.dp),
    ) {
        OutlinedTextField(
            value = tag,
            onValueChange = { tag = it },
            singleLine = true,
            label = { Text("Add a model") },
            placeholder = { Text("gemma4:26b") },
            modifier = Modifier.weight(1f),
        )
        TextButton(
            onClick = { onIntent(ModelPickerIntent.Download(tag.trim())) },
            enabled = tag.isNotBlank(),
        ) {
            Text("Download")
        }
    }
}

private fun modelDetail(
    model: InstalledModel,
    resident: Boolean,
): String {
    val size = model.size?.let { "${it / BYTES_PER_GB} GB" }
    val residency = if (resident) "Loaded" else null
    return listOfNotNull(size, residency).joinToString(" - ").ifEmpty { "Installed" }
}

private const val BYTES_PER_GB = 1_000_000_000L
