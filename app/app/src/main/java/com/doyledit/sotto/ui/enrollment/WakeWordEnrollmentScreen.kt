// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.enrollment

import android.Manifest
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.CheckCircle
import androidx.compose.material.icons.filled.GraphicEq
import androidx.compose.material.icons.filled.Mic
import androidx.compose.material3.Button
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Slider
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.State
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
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
 * voice-match gate. Reachable from first-run onboarding and from the wake-word status screen.
 *
 * The screen itself is thin: the [WakeWordEnrollmentViewModel] owns the capture and the logic, and
 * this collects its state and effects. On accept the ViewModel persists the choice and this re-arms
 * the wake-word service (a stop-then-start) so the new threshold and gate take effect. The layout
 * follows the onboarding flow's centered, icon-led style so the three phases read as one journey.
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
    // Collected but deliberately not read here (no `by`): the graph is passed down as a State and
    // read only in the oscilloscope's draw phase, so a ~10 Hz score never recomposes this screen.
    val graph = viewModel.graph.collectAsStateWithLifecycle()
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
                    .fillMaxWidth()
                    .verticalScroll(rememberScrollState())
                    .padding(horizontal = 24.dp, vertical = 20.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(16.dp),
        ) {
            when (state.phase) {
                EnrollmentPhase.Intro -> IntroBody(state, viewModel)
                EnrollmentPhase.Listening -> ListeningBody(state, graph, viewModel)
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
    Spacer(Modifier.height(8.dp))
    PhaseBadge(Icons.Filled.GraphicEq, MaterialTheme.colorScheme.primary)
    Heading("Teach Sotto your voice")
    Body(
        "Say \"Hey Sotto\" a few times. Sotto learns how sensitively to listen for your voice, " +
            "your microphone, and this room, so the wake word fires for you and not for the TV.",
    )
    if (!state.micGranted) {
        Note("The microphone is needed to hear the wake word.", MaterialTheme.colorScheme.error)
    }
    Note("Optional voice match is casual personalization, not security. Sensitive actions always ask you to confirm.")
    AdvancedToggle(state, viewModel)
    Spacer(Modifier.height(8.dp))
    Button(onClick = viewModel::onStart, modifier = Modifier.fillMaxWidth()) { Text("Start") }
}

@Composable
private fun ListeningBody(
    state: EnrollmentUiState,
    graph: State<GraphFrame>,
    viewModel: WakeWordEnrollmentViewModel,
) {
    Spacer(Modifier.height(8.dp))
    PhaseBadge(Icons.Filled.Mic, MaterialTheme.colorScheme.primary)
    Heading(if (state.advanced) "Adjust the threshold" else "Say “Hey Sotto”")
    if (!state.advanced) {
        Note("Pronounced “SOH-toe” (like “so” + “toe”).")
        CaptureProgress(state.captured, state.target)
        Body("Speak naturally. Watch your voice spike above the line.")
    }
    GraphCard(graph = graph, threshold = state.activeThreshold, flashAt = state.flashAt)
    state.error?.let { Note(it, MaterialTheme.colorScheme.error) }
    if (state.advanced) {
        ThresholdSlider(state, viewModel)
        Button(onClick = viewModel::onAccept, enabled = state.canSave, modifier = Modifier.fillMaxWidth()) {
            Text("Use this threshold")
        }
    }
    AdvancedToggle(state, viewModel)
}

@Composable
private fun CompleteBody(
    state: EnrollmentUiState,
    viewModel: WakeWordEnrollmentViewModel,
) {
    Spacer(Modifier.height(8.dp))
    PhaseBadge(Icons.Filled.CheckCircle, MaterialTheme.colorScheme.secondary)
    Heading("All set")
    Body("Calibrated a wake threshold of ${percent(state.recommendedThreshold)} from your voice.")
    state.distinctiveness?.let { VoiceMatchStrengthCard(it) }
    if (state.voiceMatchAvailable) VoiceMatchToggle(state, viewModel)
    Spacer(Modifier.height(4.dp))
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
    Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Text("Threshold ${percent(state.manualThreshold)}", style = MaterialTheme.typography.titleMedium)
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
    Surface(
        shape = RoundedCornerShape(16.dp),
        color = MaterialTheme.colorScheme.surfaceContainerLow,
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                Text("Voice match strength", style = MaterialTheme.typography.titleMedium)
                Text(label, style = MaterialTheme.typography.titleMedium, color = tint)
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
    TextButton(onClick = { viewModel.onToggleAdvanced(!state.advanced) }) {
        Text(
            if (state.advanced) "Guided setup" else "Set the threshold manually",
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
}

private fun percent(value: Float): String = "${(value * 100).toInt()}%"
