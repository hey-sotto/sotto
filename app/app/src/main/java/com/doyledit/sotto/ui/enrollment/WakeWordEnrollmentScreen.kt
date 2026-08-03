// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.enrollment

import android.Manifest
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material3.Button
import androidx.compose.material3.Checkbox
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Slider
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewmodel.compose.viewModel
import com.doyledit.sotto.WakeWordService
import com.doyledit.sotto.ui.theme.Amber
import com.doyledit.sotto.ui.theme.Coral
import com.doyledit.sotto.ui.theme.Teal
import com.doyledit.sotto.voice.enroll.VoiceDistinctiveness
import com.doyledit.sotto.voice.enroll.VoiceMatchStrength

/**
 * Wake-word enrollment (issue #390): the owner says "Hey Sotto" a few times, and the app both
 * tunes the detection threshold to their voice and (optionally) registers a voiceprint for the
 * voice-match gate. Reachable from first-run onboarding and from Settings.
 *
 * The screen itself is thin: the [WakeWordEnrollmentViewModel] owns the capture and the logic, and
 * this collects its state and effects. On accept the ViewModel persists the choice and this re-arms
 * the wake-word service (a stop-then-start) so the new threshold and gate take effect.
 *
 * Arguments:
 *     onBack: Leave without saving (also fired after a save).
 *     modifier: Layout modifier.
 *     viewModel: The enrollment ViewModel, built from the device wiring by default.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun WakeWordEnrollmentScreen(
    onBack: () -> Unit,
    modifier: Modifier = Modifier,
    viewModel: WakeWordEnrollmentViewModel =
        viewModel(factory = WakeWordEnrollmentViewModel.factory(LocalContext.current)),
) {
    val state by viewModel.state.collectAsStateWithLifecycle()
    val context = LocalContext.current
    val permissionLauncher =
        rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) {
            viewModel.onPermissionResult()
        }
    LaunchedEffect(viewModel) {
        viewModel.effects.collect { effect ->
            when (effect) {
                EnrollmentEffect.RequestMicPermission ->
                    permissionLauncher.launch(Manifest.permission.RECORD_AUDIO)
                is EnrollmentEffect.Applied -> {
                    // Re-arm so the new threshold and voice-match gate are picked up by a fresh
                    // engine build; then leave. Only starts when the wake word is on.
                    WakeWordService.stop(context)
                    if (effect.wakeWordEnabled) WakeWordService.start(context)
                    onBack()
                }
            }
        }
    }
    // The microphone is exclusive: releasing capture (which resumes the always-on loop) has to
    // happen whether the user saves, backs out, or the screen is torn down.
    DisposableEffect(viewModel) { onDispose { viewModel.onStop() } }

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
        Column(
            modifier =
                Modifier
                    .padding(innerPadding)
                    .verticalScroll(rememberScrollState())
                    .padding(24.dp),
            verticalArrangement = Arrangement.spacedBy(20.dp),
        ) {
            when (state.phase) {
                EnrollmentPhase.Intro -> IntroBody(state, viewModel)
                EnrollmentPhase.Listening -> ListeningBody(state, viewModel)
                EnrollmentPhase.Complete -> CompleteBody(state, viewModel)
            }
        }
    }
}

@Composable
private fun IntroBody(
    state: EnrollmentUiState,
    viewModel: WakeWordEnrollmentViewModel,
) {
    Text("Teach Sotto your voice", style = MaterialTheme.typography.headlineSmall)
    Text(
        "Say \"Hey Sotto\" a few times. Sotto tunes how sensitively it listens to your voice, " +
            "your microphone, and this room, so the wake word fires for you and not for the TV.",
        style = MaterialTheme.typography.bodyMedium,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
    )
    NotAuthNote()
    AdvancedToggle(state, viewModel)
    if (!state.micGranted) {
        Text(
            "The microphone is needed to hear the wake word.",
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.error,
        )
    }
    Button(onClick = viewModel::onStart, modifier = Modifier.fillMaxWidth()) {
        Text("Start")
    }
}

@Composable
private fun ListeningBody(
    state: EnrollmentUiState,
    viewModel: WakeWordEnrollmentViewModel,
) {
    val heading =
        if (state.advanced) "Adjust the threshold" else "Say \"Hey Sotto\" (${state.captured}/${state.target})"
    Text(heading, style = MaterialTheme.typography.headlineSmall)
    OscilloscopeGraph(trace = state.trace, threshold = state.activeThreshold, flashAt = state.flashAt)
    state.error?.let {
        Text(it, style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.error)
    }
    if (state.advanced) {
        ThresholdSlider(state, viewModel)
        Button(
            onClick = viewModel::onAccept,
            enabled = state.canSave,
            modifier = Modifier.fillMaxWidth(),
        ) { Text("Use this threshold") }
    } else {
        Text(
            "Speak naturally. Watch your voice spike above the line.",
            style = MaterialTheme.typography.bodyMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
    AdvancedToggle(state, viewModel)
}

@Composable
private fun CompleteBody(
    state: EnrollmentUiState,
    viewModel: WakeWordEnrollmentViewModel,
) {
    Text("All set", style = MaterialTheme.typography.headlineSmall)
    OscilloscopeGraph(trace = state.trace, threshold = state.activeThreshold, flashAt = state.flashAt)
    Text(
        "Calibrated a wake threshold of ${percent(state.recommendedThreshold)} from your voice.",
        style = MaterialTheme.typography.bodyMedium,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
    )
    state.distinctiveness?.let { VoiceMatchStrengthCard(it) }
    if (state.voiceMatchAvailable) VoiceMatchToggle(state, viewModel)
    Button(onClick = viewModel::onAccept, modifier = Modifier.fillMaxWidth()) {
        Text("Turn on the wake word")
    }
    OutlinedButton(onClick = viewModel::onRedo, modifier = Modifier.fillMaxWidth()) {
        Text("Try again")
    }
}

@Composable
private fun ThresholdSlider(
    state: EnrollmentUiState,
    viewModel: WakeWordEnrollmentViewModel,
) {
    Text(
        "Threshold ${percent(state.manualThreshold)}",
        style = MaterialTheme.typography.bodyMedium,
    )
    Slider(
        value = state.manualThreshold,
        onValueChange = viewModel::onManualThreshold,
        valueRange = WakeWordEnrollmentViewModel.SLIDER_MIN..WakeWordEnrollmentViewModel.SLIDER_MAX,
    )
    Text(
        "Lower fires more easily (and more often by mistake); higher is stricter.",
        style = MaterialTheme.typography.bodySmall,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
    )
}

@Composable
private fun VoiceMatchStrengthCard(distinctiveness: VoiceDistinctiveness) {
    val (label, tint) =
        when (distinctiveness.strength) {
            VoiceMatchStrength.STRONG -> "Strong" to Teal
            VoiceMatchStrength.FAIR -> "Fair" to Amber
            VoiceMatchStrength.WEAK -> "Weak" to Coral
        }
    val rejected = (distinctiveness.rejectedFraction * 100).toInt()
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
            Text("Voice match strength", style = MaterialTheme.typography.bodyLarge)
            Text(label, style = MaterialTheme.typography.bodyLarge, color = tint)
        }
        VoiceDistinctivenessChart(distinctiveness)
        Text(
            "Your \"Hey Sotto\" stood apart from $rejected% of a reference set of other voices. " +
                "This is a personalization aid, not a lock: a similar voice or a recording can " +
                "still get through, so sensitive actions always ask you to confirm.",
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
}

@Composable
private fun VoiceMatchToggle(
    state: EnrollmentUiState,
    viewModel: WakeWordEnrollmentViewModel,
) {
    Row(
        modifier = Modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.SpaceBetween,
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(modifier = Modifier.weight(1f)) {
            Text("Only wake for my voice", style = MaterialTheme.typography.bodyLarge)
            Text(
                "A personalization gate, not a lock. A short phrase is easy to imitate or replay, " +
                    "so it is no substitute for the per-action confirmations.",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        Switch(checked = state.voiceMatchEnabled, onCheckedChange = viewModel::onToggleVoiceMatch)
    }
}

@Composable
private fun AdvancedToggle(
    state: EnrollmentUiState,
    viewModel: WakeWordEnrollmentViewModel,
) {
    Row(
        modifier = Modifier.fillMaxWidth(),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Checkbox(checked = state.advanced, onCheckedChange = viewModel::onToggleAdvanced)
        Text("Set the threshold manually", style = MaterialTheme.typography.bodyMedium)
    }
}

@Composable
private fun NotAuthNote() {
    Text(
        "Voice match is optional and casual, not security. Sensitive actions always ask you to " +
            "confirm, wake word or not.",
        style = MaterialTheme.typography.bodySmall,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
        textAlign = TextAlign.Start,
    )
}

private fun percent(value: Float): String = "${(value * 100).toInt()}%"
