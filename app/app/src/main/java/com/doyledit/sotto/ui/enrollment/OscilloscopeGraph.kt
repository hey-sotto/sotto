// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.enrollment

import android.provider.Settings
import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.runtime.withFrameNanos
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Brush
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
 * left to right, a threshold line the owner is calibrating against, and a teal flash when an
 * utterance is captured. It is feedback, not decoration: the user watches their "Hey Sotto" spike
 * above the line, and (in advanced mode) sees where a slider-chosen line sits against their voice.
 *
 * The microphone delivers scores in ~100 ms bursts, so drawing only when data arrives makes the
 * scroll jump a whole step at a time. Instead the trace slides continuously at the display refresh
 * rate ([withFrameNanos]) between data ticks and a new point enters seamlessly at the right edge.
 *
 * Honors the system "remove animations" setting: with it on, nothing slides or pulses.
 *
 * Arguments:
 *     trace: The recent per-hop scores, oldest first (each in [0, 1]).
 *     threshold: The detection threshold to draw as a horizontal line.
 *     flashAt: When the last utterance was captured, or null; drives the flash.
 *     modifier: Layout modifier.
 */
@Composable
fun OscilloscopeGraph(
    trace: List<Float>,
    threshold: Float,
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

    // The fraction of a sample interval elapsed since the last score arrived, advanced every frame.
    // Keyed on the trace instance (a fresh list per update), so it restarts as each score lands.
    var subStep by remember { mutableFloatStateOf(0f) }
    if (!reduceMotion) {
        LaunchedEffect(trace) {
            val start = withFrameNanos { it }
            while (true) {
                val now = withFrameNanos { it }
                subStep = ((now - start).toFloat() / SAMPLE_PERIOD_NANOS).coerceIn(0f, 1f)
            }
        }
    }

    Canvas(
        modifier
            .fillMaxWidth()
            .height(GRAPH_HEIGHT.dp),
    ) {
        drawGraph(trace, threshold, flash.value, if (reduceMotion) 0f else subStep)
    }
}

private fun DrawScope.drawGraph(
    trace: List<Float>,
    threshold: Float,
    flashAlpha: Float,
    subStep: Float,
) {
    drawRect(color = Ink1)
    val thresholdY = size.height * (1f - threshold.coerceIn(0f, 1f))
    drawLine(
        color = OutlineDim,
        start = Offset(0f, thresholdY),
        end = Offset(size.width, thresholdY),
        strokeWidth = 1.5f,
    )
    drawTrace(trace, subStep)
    if (flashAlpha > 0f) {
        drawRect(color = Teal.copy(alpha = flashAlpha * FLASH_MAX_ALPHA))
    }
}

private fun DrawScope.drawTrace(
    trace: List<Float>,
    subStep: Float,
) {
    if (trace.size < 2) return
    val step = size.width / (MAX_TRACE - 1).toFloat()
    // Newest sample at the right edge; the whole line shifts left by up to one step between ticks.
    val offset = size.width - step * (trace.size - 1) - subStep * step

    fun x(index: Int) = offset + step * index

    fun y(score: Float) = size.height * (1f - score.coerceIn(0f, 1f))

    val line =
        Path().apply {
            trace.forEachIndexed { index, score ->
                if (index == 0) moveTo(x(index), y(score)) else lineTo(x(index), y(score))
            }
        }
    // A soft amber fill under the line, then the line itself.
    val fill =
        Path().apply {
            addPath(line)
            lineTo(x(trace.size - 1), size.height)
            lineTo(x(0), size.height)
            close()
        }
    drawPath(fill, brush = Brush.verticalGradient(listOf(Amber.copy(alpha = 0.22f), Amber.copy(alpha = 0f))))
    drawPath(line, color = Amber, style = Stroke(width = 2.5f, cap = StrokeCap.Round))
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

/** Roughly the interval between scores from the mic (~90 ms), used to pace the smooth scroll. */
private const val SAMPLE_PERIOD_NANOS = 90_000_000f
