// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.enrollment

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material3.Button
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.LifecycleResumeEffect
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewmodel.compose.viewModel
import com.doyledit.sotto.WakeWordService
import com.doyledit.sotto.ui.theme.Amber
import com.doyledit.sotto.ui.theme.Coral
import com.doyledit.sotto.ui.theme.Teal
import com.doyledit.sotto.voice.enroll.VoiceMatchStrength

/**
 * The wake-word status screen (issue #390): the way back to your calibration after enrollment.
 * It shows where your voice sits against the reference voices, lets you flip the wake word and
 * "only wake for my voice" without re-recording, and sends you to recalibrate when you want to.
 *
 * Arguments:
 *     onBack: Leave the screen.
 *     onRecalibrate: Open the enrollment capture to (re)calibrate.
 *     modifier: Layout modifier.
 *     viewModel: The status ViewModel, built from the device wiring by default.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun WakeWordStatusScreen(
    onBack: () -> Unit,
    onRecalibrate: () -> Unit,
    modifier: Modifier = Modifier,
    viewModel: WakeWordStatusViewModel = viewModel(factory = WakeWordStatusViewModel.factory(LocalContext.current)),
) {
    val state by viewModel.state.collectAsStateWithLifecycle()
    val context = LocalContext.current
    // Recalibration happens on another screen, so re-read on every resume to pick up a new voiceprint.
    LifecycleResumeEffect(viewModel) {
        viewModel.reload()
        onPauseOrDispose {}
    }
    LaunchedEffect(viewModel) {
        viewModel.effects.collect { effect ->
            when (effect) {
                is WakeWordStatusEffect.ReArm -> {
                    WakeWordService.stop(context)
                    if (effect.wakeWordOn) WakeWordService.start(context)
                }
            }
        }
    }
    Scaffold(
        modifier = modifier,
        topBar = {
            TopAppBar(
                title = { Text("Wake word") },
                navigationIcon = {
                    IconButton(onClick = onBack) {
                        Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Back")
                    }
                },
            )
        },
    ) { innerPadding ->
        if (state.loading) return@Scaffold
        Column(
            modifier =
                Modifier
                    .padding(innerPadding)
                    .verticalScroll(rememberScrollState())
                    .padding(24.dp),
            verticalArrangement = Arrangement.spacedBy(16.dp),
        ) {
            StatusCard {
                ToggleRow(
                    title = "Listen for \"Hey Sotto\"",
                    subtitle = "Fires at ${percentOf(state.wakeThreshold)} confidence, tuned to your voice.",
                    checked = state.wakeWordOn,
                    onCheckedChange = viewModel::onToggleWakeWord,
                    enabled = true,
                )
            }
            if (state.voiceMatchAvailable) {
                StatusCard { VoiceMatchSection(state, viewModel) }
            }
            Button(onClick = onRecalibrate, modifier = Modifier.fillMaxWidth()) {
                Text(if (state.enrolled) "Recalibrate" else "Set up the wake word")
            }
        }
    }
}

@Composable
private fun StatusCard(content: @Composable ColumnScope.() -> Unit) {
    Surface(
        shape = RoundedCornerShape(16.dp),
        color = MaterialTheme.colorScheme.surfaceContainerLow,
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(
            modifier = Modifier.padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
            content = content,
        )
    }
}

@Composable
private fun VoiceMatchSection(
    state: WakeWordStatusUiState,
    viewModel: WakeWordStatusViewModel,
) {
    val distinctiveness = state.distinctiveness
    if (distinctiveness == null) {
        Text(
            "Set up \"only wake for my voice\" by calibrating below.",
            style = MaterialTheme.typography.bodyMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        return
    }
    val (label, tint) =
        when (distinctiveness.strength) {
            VoiceMatchStrength.STRONG -> "Strong" to Teal
            VoiceMatchStrength.FAIR -> "Fair" to Amber
            VoiceMatchStrength.WEAK -> "Weak" to Coral
        }
    Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
        Text("Voice match", style = MaterialTheme.typography.bodyLarge)
        Text(label, style = MaterialTheme.typography.bodyLarge, color = tint)
    }
    VoiceDistinctivenessChart(distinctiveness)
    ToggleRow(
        title = "Only wake for my voice",
        subtitle = "A personalization aid, not a lock; sensitive actions still ask you to confirm.",
        checked = state.voiceMatchEnabled,
        onCheckedChange = viewModel::onToggleVoiceMatch,
        enabled = state.enrolled,
    )
}

@Composable
private fun ToggleRow(
    title: String,
    subtitle: String,
    checked: Boolean,
    onCheckedChange: (Boolean) -> Unit,
    enabled: Boolean,
) {
    Row(
        modifier = Modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.SpaceBetween,
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(modifier = Modifier.weight(1f)) {
            Text(title, style = MaterialTheme.typography.bodyLarge)
            Text(
                subtitle,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        Switch(checked = checked, onCheckedChange = onCheckedChange, enabled = enabled)
    }
}

private fun percentOf(value: Float): String = "${(value * 100).toInt()}%"
