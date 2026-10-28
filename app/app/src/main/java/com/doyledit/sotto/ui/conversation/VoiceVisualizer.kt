// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import androidx.compose.animation.core.FastOutSlowInEasing
import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.size
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.lerp
import androidx.compose.ui.unit.dp

/**
 * A live audio-reactive orb (issue #388): a bright amber core over a soft glow, ringed by ripples
 * that expand and fade on a continuous clock. The core swells with the mic level while Listening,
 * breathes gently while Speaking, and idles dim otherwise; the ripples and glow brighten with the
 * same energy, so the whole thing reads as "alive and hearing you" rather than a flat dot. Shared
 * by the full-screen voice mode and the compact wake overlay.
 *
 * Arguments:
 *     phase: The current voice-turn stage, which sets the resting animation and energy.
 *     level: The live mic amplitude (0..1); the core and ripples react to it while Listening.
 *     size: The orb's diameter in dp.
 */
@Composable
internal fun VoiceVisualizer(
    phase: VoicePhase,
    level: Float,
    modifier: Modifier = Modifier,
    size: Int = ORB_SIZE,
) {
    val primary = MaterialTheme.colorScheme.primary
    val core = lerp(primary, Color.White, 0.35f)
    val transition = rememberInfiniteTransition(label = "viz")
    // Ripples expand on a single continuous clock so the motion never stalls between mic reads.
    val ripple by transition.animateFloat(
        initialValue = 0f,
        targetValue = 1f,
        animationSpec = infiniteRepeatable(tween(RIPPLE_MS, easing = LinearEasing)),
        label = "ripple",
    )
    val pulse by transition.animateFloat(
        initialValue = 0.92f,
        targetValue = 1.08f,
        animationSpec = infiniteRepeatable(tween(PULSE_MS, easing = FastOutSlowInEasing), RepeatMode.Reverse),
        label = "pulse",
    )
    // Smooth the mic level so the core glides instead of jittering frame to frame.
    val reactive by animateFloatAsState(targetValue = level.coerceIn(0f, 1f), label = "level")

    Canvas(modifier = modifier.size(size.dp)) {
        val energy = visualizerEnergy(phase, reactive)
        drawGlow(primary, energy)
        drawRipples(primary, ripple, energy)
        drawCore(core, primary, coreRadius(phase, reactive, pulse))
    }
}

/** How lively the visualizer is this frame: mic-reactive while listening, gentle otherwise. */
private fun visualizerEnergy(
    phase: VoicePhase,
    reactive: Float,
): Float =
    when (phase) {
        VoicePhase.Listening -> 0.35f + 0.65f * reactive
        VoicePhase.Speaking -> 0.6f
        VoicePhase.Thinking -> 0.32f
        VoicePhase.Idle -> 0.24f
    }

/** The core radius as a fraction of the orb: swells with the level while listening. */
private fun coreRadius(
    phase: VoicePhase,
    reactive: Float,
    pulse: Float,
): Float =
    when (phase) {
        VoicePhase.Listening -> 0.42f + 0.30f * reactive
        VoicePhase.Speaking -> 0.52f * pulse
        else -> 0.40f * pulse
    }.coerceIn(0.30f, 0.86f)

/** A soft radial glow filling the orb, brighter with energy. */
private fun DrawScope.drawGlow(
    primary: Color,
    energy: Float,
) {
    val r = size.minDimension / 2f
    drawCircle(
        brush = Brush.radialGradient(listOf(primary.copy(alpha = 0.30f * energy), Color.Transparent), center, r),
        radius = r,
        center = center,
    )
}

/** Staggered ripple rings expanding outward and fading, on the shared clock. */
private fun DrawScope.drawRipples(
    primary: Color,
    ripple: Float,
    energy: Float,
) {
    val r = size.minDimension / 2f
    for (i in 0 until RIPPLE_RINGS) {
        val p = (ripple + i.toFloat() / RIPPLE_RINGS) % 1f
        val alpha = (1f - p) * 0.5f * energy
        if (alpha > 0.01f) {
            drawCircle(
                color = primary.copy(alpha = alpha),
                radius = r * (0.34f + 0.62f * p),
                center = center,
                style = Stroke(width = (1.5f + 3f * energy).dp.toPx()),
            )
        }
    }
}

/** The bright amber core, a radial gradient from a lightened centre out to the primary. */
private fun DrawScope.drawCore(
    core: Color,
    primary: Color,
    scale: Float,
) {
    val coreR = (size.minDimension / 2f) * scale
    drawCircle(
        brush = Brush.radialGradient(listOf(core, primary), center, coreR),
        radius = coreR,
        center = center,
    )
}

private const val ORB_SIZE = 160
private const val PULSE_MS = 1_600
private const val RIPPLE_MS = 2_600
private const val RIPPLE_RINGS = 3
