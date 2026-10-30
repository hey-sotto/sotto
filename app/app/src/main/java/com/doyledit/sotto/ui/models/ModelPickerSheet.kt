// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.models

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Check
import androidx.compose.material3.CircularProgressIndicator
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
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.doyledit.sotto.models.ModelPickerIntent
import com.doyledit.sotto.models.ModelPickerRow
import com.doyledit.sotto.models.ModelPickerUiState
import com.doyledit.sotto.ui.theme.Amber
import com.doyledit.sotto.ui.theme.Coral
import com.doyledit.sotto.ui.theme.Muted
import com.doyledit.sotto.ui.theme.Teal

/**
 * The model picker's sheet content (issue #226, #418): one row per model, the recommended
 * model first (installed or not), each with its one-line verdict, then a field to download
 * another model and a link to the published comparison.
 *
 * Sotto runs one model on the Mac. Picking an installed row makes it the model every turn
 * runs on and pins it resident; a row that is not installed offers a download instead. The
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
                // The sheet draws under the navigation bar, so the last row (the
                // download field) needs the bar's height below it to stay tappable.
                .navigationBarsPadding()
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
        val sizes = state.installed.associate { it.name to it.size }
        state.rows.forEach { row ->
            ModelRow(
                row = row,
                presentation = ModelRowPresentation.of(row, state.switchingTo),
                detail = modelDetail(sizes[row.tag], resident = row.isLoaded),
                downloadEnabled = state.download == null,
                onIntent = onIntent,
            )
        }
        DownloadSection(state = state, onIntent = onIntent)
        state.evaluationsUrl?.let { url ->
            val uriHandler = LocalUriHandler.current
            TextButton(
                onClick = { uriHandler.openUri(url) },
                modifier = Modifier.padding(top = 8.dp),
            ) {
                Text("Compare all evaluated models")
            }
        }
    }
}

/**
 * One model. An installed row not in use is selectable; a row that is not installed (the
 * recommended model on a fresh mini, or a model in use that was removed) offers a download
 * instead. The `In use` mark follows the Mac's answer alone, beside a download when the
 * model in use is not installed. [presentation] holds every one of those decisions.
 */
@Composable
private fun ModelRow(
    row: ModelPickerRow,
    presentation: ModelRowPresentation,
    detail: String?,
    downloadEnabled: Boolean,
    onIntent: (ModelPickerIntent) -> Unit,
) {
    Row(
        verticalAlignment = Alignment.CenterVertically,
        modifier =
            Modifier
                .fillMaxWidth()
                .selectable(
                    selected = row.inUse,
                    enabled = row.isInstalled,
                    onClick = { if (presentation.selectable) onIntent(ModelPickerIntent.SelectActive(row.tag)) },
                ).padding(vertical = 12.dp),
    ) {
        Column(modifier = Modifier.weight(1f)) {
            Text(row.tag, style = MaterialTheme.typography.bodyLarge, maxLines = 1, overflow = TextOverflow.Ellipsis)
            if (presentation.showsRecommendedLabel) {
                Text("Recommended", style = MaterialTheme.typography.labelMedium, color = Teal)
            }
            Text(
                row.verdictLine,
                style = MaterialTheme.typography.bodySmall,
                color = verdictTint(row.evaluation?.verdict),
            )
            detail?.let {
                Text(it, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        }
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            if (presentation.isSwitching) {
                // The Mac has not confirmed yet, so the in-use mark stays where it was.
                CircularProgressIndicator(modifier = Modifier.size(SWITCHING_INDICATOR_SIZE), strokeWidth = 2.dp)
            }
            if (presentation.showsInUse) {
                // Decorative: the "In use" text beside it says the same thing.
                Icon(Icons.Filled.Check, contentDescription = null, tint = Amber)
                Text("In use", style = MaterialTheme.typography.labelMedium, color = Amber)
            }
            if (presentation.showsDownload) {
                TextButton(
                    onClick = { onIntent(ModelPickerIntent.Download(row.tag)) },
                    enabled = downloadEnabled,
                ) {
                    Text("Download")
                }
            }
        }
    }
}

/**
 * The tint of a row's verdict line, keyed by the Mac's verdict code. The Mac app uses the
 * same table, so a verdict reads the same color on both.
 *
 * @param verdict the verdict code, or null when the model has no evaluation.
 */
internal fun verdictTint(verdict: String?): Color =
    when (verdict) {
        "recommended", "comparable", "above" -> Teal
        "weaker" -> Amber
        "not_fit_safety", "not_fit_latency" -> Coral
        else -> Muted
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
    size: Long?,
    resident: Boolean,
): String? {
    val gigabytes = size?.let { "${it / BYTES_PER_GB} GB" }
    val residency = if (resident) "Loaded" else null
    return listOfNotNull(gigabytes, residency).joinToString(" - ").ifEmpty { null }
}

private const val BYTES_PER_GB = 1_000_000_000L
private val SWITCHING_INDICATOR_SIZE = 16.dp
