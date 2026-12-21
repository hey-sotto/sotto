// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import android.Manifest
import android.content.pm.PackageManager
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.GraphicEq
import androidx.compose.material.icons.filled.Mic
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.doyledit.sotto.chat.ConversationIntent
import com.doyledit.sotto.chat.ConversationViewModel
import com.doyledit.sotto.ui.a11y.SpokenText
import com.doyledit.sotto.ui.a11y.announces
import com.doyledit.sotto.ui.a11y.decorative
import com.doyledit.sotto.voice.DictationEngine
import kotlinx.coroutines.delay

/**
 * Wires on-device dictation to the composer (Claude-style): tap the mic to start
 * capturing (nothing leaves the phone), watch the words stream in italic above the
 * composer, then confirm to drop the text into the box to edit and send, or cancel to
 * discard. RECORD_AUDIO is requested on first use.
 */
@Composable
fun rememberVoiceControls(
    chat: ConversationViewModel,
    dictation: DictationEngine,
    active: Boolean,
): VoiceControls {
    val context = LocalContext.current
    val state by dictation.state.collectAsStateWithLifecycle()
    val permission =
        rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
            if (granted) dictation.start()
        }
    // The dictation engine is shared with voice mode; ignore its state while voice mode is
    // driving it so a spoken utterance does not leak into the composer's text field.
    // The box as it stood when the owner tapped stop: an edit made while the Mac was answering wins.
    var atStop by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(state.finalText, active) {
        if (active) {
            state.finalText?.takeIf { it.isNotBlank() }?.let { text ->
                val current = chat.state.value.input
                chat.onIntent(ConversationIntent.InputChanged(ComposerDictation.resolve(current, atStop, text)))
                atStop = null
                dictation.cancel()
            }
        }
    }
    return VoiceControls(
        isListening = active && state.isListening,
        partialText = if (active) state.partialText else "",
        level = state.level,
        error = if (active) state.error else null,
        onStart = {
            val granted =
                ContextCompat.checkSelfPermission(context, Manifest.permission.RECORD_AUDIO)
            if (granted == PackageManager.PERMISSION_GRANTED) {
                dictation.start()
            } else {
                permission.launch(Manifest.permission.RECORD_AUDIO)
            }
        },
        onConfirm = {
            atStop = chat.state.value.input
            dictation.stop()
        },
        onCancel = { dictation.cancel() },
    )
}

/**
 * The live transcript shown above the composer while dictating: the growing partial in
 * italic (or a hint before the first words), or the error if capture failed. Hidden
 * when idle.
 */
@Composable
fun TranscriptPreview(controls: VoiceControls) {
    if (!controls.isListening && controls.error == null) return
    Surface(
        color = MaterialTheme.colorScheme.surfaceContainerHigh,
        shape = RoundedCornerShape(topStart = 20.dp, topEnd = 20.dp),
        tonalElevation = 2.dp,
        // Assertive: the user is holding still waiting to hear whether their words landed, so
        // this is the one place worth cutting off whatever else is being spoken.
        modifier =
            Modifier
                .fillMaxWidth()
                .announces(
                    SpokenText.transcript(controls.partialText, controls.error),
                    assertive = true,
                ),
    ) {
        val error = controls.error
        if (error != null) {
            Text(
                text = error,
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.error,
                modifier = Modifier.padding(horizontal = 20.dp, vertical = 14.dp),
            )
        } else {
            Text(
                text = controls.partialText.ifBlank { "Listening…" },
                style = MaterialTheme.typography.bodyLarge,
                fontStyle = FontStyle.Italic,
                color =
                    if (controls.partialText.isBlank()) {
                        MaterialTheme.colorScheme.onSurfaceVariant
                    } else {
                        MaterialTheme.colorScheme.onSurface
                    },
                modifier = Modifier.padding(horizontal = 20.dp, vertical = 14.dp),
            )
        }
    }
}

/**
 * The listening composer row that replaces the text field while dictating: cancel on the
 * left, the voice-reactive waveform filling the middle, confirm on the right.
 */
@Composable
fun DictationBar(controls: VoiceControls) {
    Row(
        modifier = Modifier.fillMaxWidth().padding(8.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        RoundIconButton(
            icon = Icons.Filled.Close,
            description = "Cancel dictation",
            container = MaterialTheme.colorScheme.surfaceContainerHighest,
            content = MaterialTheme.colorScheme.onSurfaceVariant,
            onClick = controls.onCancel,
        )
        Waveform(level = controls.level, modifier = Modifier.weight(1f))
        RoundIconButton(
            icon = Icons.Filled.Check,
            description = "Use dictation",
            container = MaterialTheme.colorScheme.primary,
            content = MaterialTheme.colorScheme.onPrimary,
            onClick = controls.onConfirm,
        )
    }
}

/** Tap-to-dictate button that sits in the idle composer next to the text field. */
@Composable
fun MicButton(controls: VoiceControls) {
    RoundIconButton(
        icon = Icons.Filled.Mic,
        description = "Dictate",
        container = MaterialTheme.colorScheme.surfaceContainerHighest,
        content = MaterialTheme.colorScheme.onSurfaceVariant,
        onClick = controls.onStart,
    )
}

/** A callback that runs [onGranted] once RECORD_AUDIO is held, requesting it first if not. */
@Composable
fun rememberMicPermissionGate(onGranted: () -> Unit): () -> Unit {
    val context = LocalContext.current
    val launcher =
        rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
            if (granted) onGranted()
        }
    return {
        val granted = ContextCompat.checkSelfPermission(context, Manifest.permission.RECORD_AUDIO)
        if (granted == PackageManager.PERMISSION_GRANTED) {
            onGranted()
        } else {
            launcher.launch(Manifest.permission.RECORD_AUDIO)
        }
    }
}

/** Enters the hands-free voice conversation (the Claude-style waveform button). */
@Composable
fun VoiceModeButton(onClick: () -> Unit) {
    RoundIconButton(
        icon = Icons.Filled.GraphicEq,
        description = "Voice mode",
        container = MaterialTheme.colorScheme.primary,
        content = MaterialTheme.colorScheme.onPrimary,
        onClick = onClick,
    )
}

/**
 * A scrolling bar waveform driven by the live mic amplitude: each new [level] pushes a
 * bar in from the right, so the row rises and falls with the voice. Purely reactive, no
 * placeholder animation.
 */
@Composable
private fun Waveform(
    level: Float,
    modifier: Modifier = Modifier,
) {
    val bars = remember { mutableStateListOf<Float>().apply { repeat(BAR_COUNT) { add(0f) } } }
    // Scroll on a steady tick (not on level changes) so the row keeps flowing even
    // during silence, when the gated level sits flat at zero.
    val current = rememberUpdatedState(level)
    LaunchedEffect(Unit) {
        while (true) {
            bars.removeAt(0)
            bars.add(current.value)
            delay(WAVE_TICK_MS)
        }
    }
    // Not read out: the amplitude changes on every 64ms tick, and a focused node whose
    // description changes is re-announced each time, which would leave a reader stuck between
    // Cancel and Confirm listening to a number. The assertive transcript above already says
    // that capture is live and what it has heard.
    Row(
        modifier = modifier.height(BAR_MAX.dp).decorative(),
        horizontalArrangement = Arrangement.spacedBy(2.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        bars.forEach { value ->
            // Ease the amplitude so quiet speech still shows and peaks do not clip flat.
            val animated by animateFloatAsState(targetValue = value, label = "bar")
            val barHeight = BAR_MIN + animated.coerceIn(0f, 1f) * (BAR_MAX - BAR_MIN)
            Box(
                modifier =
                    Modifier
                        .weight(1f)
                        .height(barHeight.dp)
                        .clip(RoundedCornerShape(2.dp))
                        .background(MaterialTheme.colorScheme.primary),
            )
        }
    }
}

@Composable
internal fun RoundIconButton(
    icon: androidx.compose.ui.graphics.vector.ImageVector,
    description: String,
    container: androidx.compose.ui.graphics.Color,
    content: androidx.compose.ui.graphics.Color,
    onClick: () -> Unit,
) {
    Surface(
        onClick = onClick,
        shape = CircleShape,
        color = container,
        modifier = Modifier.size(48.dp),
    ) {
        Box(contentAlignment = Alignment.Center) {
            Icon(icon, contentDescription = description, tint = content)
        }
    }
}

private const val BAR_COUNT = 40
private const val BAR_MIN = 3f
private const val BAR_MAX = 60f
private const val WAVE_TICK_MS = 64L
