// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.enrollment

import android.provider.Settings
import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import com.doyledit.sotto.ui.theme.Amber
import com.doyledit.sotto.ui.theme.Ink1
import com.doyledit.sotto.ui.theme.OutlineDim
import com.doyledit.sotto.ui.theme.Teal

/**
 * A small "oscilloscope" of the live wake score (issue #390): the per-hop probability scrolling
 * left to right, a threshold line the owner is calibrating against, a live dot at the leading edge,
 * and a teal flash when an utterance is captured. It is feedback, not decoration: the user watches
 * their "Hey Sotto" spike above the line (the trace goes teal the instant it clears the line, so the
 * response is immediate rather than waiting for the capture) and, in advanced mode, sees where a
 * slider-chosen line sits against their voice.
 *
 * The microphone delivers a score about every 100 ms, so drawing only when one arrives would step
 * the scroll ~10 times a second. Instead the trace slides on Compose's animation clock ([Animatable]
 * over a [tween]) between arrivals, redrawing every display frame, and a new point enters seamlessly
 * at the right edge. Honors the system "remove animations" setting: with it on, nothing slides.
 *
 * Arguments:
 *     trace: The recent per-hop scores, oldest first (each in [0, 1]).
 *     threshold: The detection threshold to draw as a horizontal line.
 *     liveScore: The latest score, drawn as the leading dot and deciding the trace colour.
 *     flashAt: When the last utterance was captured, or null; drives the flash.
 *     modifier: Layout modifier.
 */
@Composable
fun OscilloscopeGraph(
    trace: List<Float>,
    threshold: Float,
    liveScore: Float,
    flashAt: Long?,
    modifier: Modifier = Modifier,
) {
    val reduceMotion = rememberReduceMotion()
    val flash = remember { Animatable(0f) }
    LaunchedEffect(flashAt) {
        if (flashAt == null) return@LaunchedEffect
        flash.snapTo(1f)
        if (!reduceMotion) flash.animateTo(0f, tween(durationMillis = FLASH_MILLIS))
    }

    // Horizontal scroll on Compose's animation clock: each new score snaps the phase to 0 and
    // animates it to 1 over the measured inter-score interval, sliding the trace one sample-width.
    // Driving it with an Animatable (rather than a hand-rolled frame loop writing a state each
    // frame) is what guarantees a real per-frame redraw, so the line moves at the display refresh
    // rate between the ~10 Hz score updates instead of stepping once per update.
    val scroll = remember { Animatable(0f) }
    val lastArrivalNanos = remember { mutableLongStateOf(0L) }
    val intervalMs = remember { mutableIntStateOf(DEFAULT_INTERVAL_MS) }
    LaunchedEffect(trace) {
        val now = System.nanoTime()
        val prev = lastArrivalNanos.longValue
        if (prev != 0L) {
            val deltaMs = ((now - prev) / NANOS_PER_MS).toInt()
            if (deltaMs in MIN_INTERVAL_MS..MAX_INTERVAL_MS) {
                intervalMs.intValue = (intervalMs.intValue + deltaMs) / 2
            }
        }
        lastArrivalNanos.longValue = now
        scroll.snapTo(0f)
        if (!reduceMotion) {
            scroll.animateTo(1f, tween(durationMillis = intervalMs.intValue, easing = LinearEasing))
        }
    }

    Canvas(
        modifier
            .fillMaxWidth()
            .height(GRAPH_HEIGHT.dp),
    ) {
        drawGraph(trace, threshold, liveScore, flash.value, scroll.value)
    }
}

private fun DrawScope.drawGraph(
    trace: List<Float>,
    threshold: Float,
    liveScore: Float,
    flashAlpha: Float,
    scroll: Float,
) {
    drawRect(color = Ink1)
    val thresholdY = size.height * (1f - threshold.coerceIn(0f, 1f))
    drawLine(
        color = OutlineDim,
        start = Offset(0f, thresholdY),
        end = Offset(size.width, thresholdY),
        strokeWidth = 1.5f,
    )
    // Teal the instant the live level clears the line, so crossing it reads immediately.
    val color = if (liveScore >= threshold) Teal else Amber
    drawTrace(trace, scroll, color)
    val liveY = size.height * (1f - liveScore.coerceIn(0f, 1f))
    drawCircle(color = color, radius = LEADING_DOT_RADIUS, center = Offset(size.width - LEADING_DOT_RADIUS, liveY))
    if (flashAlpha > 0f) {
        drawRect(color = Teal.copy(alpha = flashAlpha * FLASH_MAX_ALPHA))
    }
}

private fun DrawScope.drawTrace(
    trace: List<Float>,
    scroll: Float,
    color: Color,
) {
    if (trace.size < 2) return
    val step = size.width / (MAX_TRACE - 1).toFloat()
    // Newest sample at the right edge; the whole line shifts left by up to one step between ticks.
    val offset = size.width - step * (trace.size - 1) - scroll * step

    fun x(index: Int) = offset + step * index

    fun y(score: Float) = size.height * (1f - score.coerceIn(0f, 1f))

    val line =
        Path().apply {
            trace.forEachIndexed { index, score ->
                if (index == 0) moveTo(x(index), y(score)) else lineTo(x(index), y(score))
            }
        }
    // A soft fill under the line, then the line itself, both in the current colour.
    val fill =
        Path().apply {
            addPath(line)
            lineTo(x(trace.size - 1), size.height)
            lineTo(x(0), size.height)
            close()
        }
    drawPath(fill, brush = Brush.verticalGradient(listOf(color.copy(alpha = 0.22f), color.copy(alpha = 0f))))
    drawPath(line, color = color, style = Stroke(width = 2.5f, cap = StrokeCap.Round))
}

/** Whether the system "remove animations" accessibility setting is on (animator scale is 0). */
@Composable
fun rememberReduceMotion(): Boolean {
    val context = LocalContext.current
    return remember(context) {
        val scale =
            Settings.Global.getFloat(
                context.contentResolver,
                Settings.Global.ANIMATOR_DURATION_SCALE,
                1f,
            )
        scale == 0f
    }
}

private const val GRAPH_HEIGHT = 140
private const val FLASH_MILLIS = 600
private const val FLASH_MAX_ALPHA = 0.35f
private const val LEADING_DOT_RADIUS = 5f
private const val NANOS_PER_MS = 1_000_000L

/** Seed and bounds for the measured inter-score interval (~100 ms frames), pacing the scroll. */
private const val DEFAULT_INTERVAL_MS = 100
private const val MIN_INTERVAL_MS = 60
private const val MAX_INTERVAL_MS = 180
