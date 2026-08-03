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
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Path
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
 * Honors the system "remove animations" setting: with it on, the flash is a static teal frame
 * rather than a fading pulse, and nothing animates.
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
        if (reduceMotion) {
            flash.snapTo(1f)
        } else {
            flash.snapTo(1f)
            flash.animateTo(0f, tween(durationMillis = FLASH_MILLIS))
        }
    }
    Canvas(
        modifier
            .fillMaxWidth()
            .height(GRAPH_HEIGHT.dp),
    ) {
        drawGraph(trace, threshold, flash.value)
    }
}

private fun DrawScope.drawGraph(
    trace: List<Float>,
    threshold: Float,
    flashAlpha: Float,
) {
    drawRect(color = Ink1)
    val thresholdY = size.height * (1f - threshold.coerceIn(0f, 1f))
    drawLine(
        color = OutlineDim,
        start = Offset(0f, thresholdY),
        end = Offset(size.width, thresholdY),
        strokeWidth = 1.5f,
    )
    drawTrace(trace)
    if (flashAlpha > 0f) {
        drawRect(color = Teal.copy(alpha = flashAlpha * FLASH_MAX_ALPHA))
    }
}

private fun DrawScope.drawTrace(trace: List<Float>) {
    if (trace.size < 2) return
    val step = size.width / (MAX_TRACE - 1).toFloat()
    val offset = size.width - step * (trace.size - 1)
    val path = Path()
    trace.forEachIndexed { index, score ->
        val x = offset + step * index
        val y = size.height * (1f - score.coerceIn(0f, 1f))
        if (index == 0) path.moveTo(x, y) else path.lineTo(x, y)
    }
    drawPath(path, color = Amber, style = Stroke(width = 2.5f))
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
