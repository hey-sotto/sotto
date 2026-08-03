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
import androidx.compose.runtime.State
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.withFrameNanos
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.preferredFrameRate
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
 * The microphone delivers a score about every 100 ms. The critical thing is that a score must NOT
 * recompose the screen: it redraws only, by reading the [GraphFrame] in the draw phase. Recomposing
 * the tree every 100 ms overran the frame budget once per cycle and dropped a frame, which is what
 * read as a stepping line. Between scores a continuous frame clock ([withFrameNanos], also read in
 * the draw) advances the scroll by elapsed-time-since-the-last-score, so the line slides smoothly at
 * the display refresh rate. Honors the system "remove animations" setting: with it on, nothing
 * slides.
 *
 * Arguments:
 *     graph: The fast graph data (trace, live score, sequence), read in the draw phase.
 *     threshold: The detection threshold to draw as a horizontal line.
 *     flashAt: When the last utterance was captured, or null; drives the flash.
 *     modifier: Layout modifier.
 */
@Composable
fun OscilloscopeGraph(
    graph: State<GraphFrame>,
    threshold: Float,
    flashAt: Long?,
    modifier: Modifier = Modifier,
) {
    val reduceMotion = rememberReduceMotion()
    val flash = remember { Animatable(0f) }
    LaunchedEffect(flashAt) {
        // Under "remove animations" the flash is skipped entirely rather than lit-and-left: with
        // no animateTo to clear it, snapping to 1f stuck a permanent teal wash over the graph. The
        // filled progress dot already conveys the capture, so no flash there is the right behavior.
        if (flashAt == null || reduceMotion) return@LaunchedEffect
        flash.snapTo(1f)
        flash.animateTo(0f, tween(durationMillis = FLASH_MILLIS))
    }

    // One always-running frame clock, read in the draw so the trace redraws every frame. The scroll
    // is anchored to each score's arrival (detected by [GraphFrame.seq]) via plain, non-observable
    // holders updated inside the draw, so a score neither recomposes nor relaunches an effect.
    val frameNanos = remember { mutableLongStateOf(0L) }
    val anchor = remember { ScrollAnchor() }
    LaunchedEffect(reduceMotion) {
        if (reduceMotion) return@LaunchedEffect
        while (true) frameNanos.longValue = withFrameNanos { it }
    }

    Canvas(
        modifier
            .fillMaxWidth()
            .height(GRAPH_HEIGHT.dp)
            // Ask for a high frame rate: on a variable-refresh (LTPO) display the system otherwise
            // caps a small animation at 60 Hz, and the slow scroll reads as choppy on a 120 Hz panel.
            .preferredFrameRate(HIGH_FRAME_RATE),
    ) {
        val frame = graph.value // draw-phase read: a new score redraws, it does not recompose
        val now = frameNanos.longValue // draw-phase read: advances the scroll every frame
        anchor.onFrame(frame.seq, now)
        val subStep =
            if (reduceMotion || anchor.arrivalNanos == 0L) {
                0f
            } else {
                val elapsed = (now - anchor.arrivalNanos).toFloat()
                (elapsed / (anchor.periodNanos * SCROLL_STRETCH)).coerceIn(0f, 1f)
            }
        drawGraph(frame.trace, threshold, frame.liveScore, flash.value, subStep)
    }
}

/**
 * Anchors the scroll to score arrivals without any observable state, so updating it inside the draw
 * neither recomposes nor invalidates. On a new sequence number it stamps the arrival with the frame
 * time and adapts the period estimate from the gap to the previous one.
 */
private class ScrollAnchor {
    private var seq = -1
    var arrivalNanos = 0L
        private set
    var periodNanos = DEFAULT_PERIOD_NANOS.toFloat()
        private set

    fun onFrame(
        currentSeq: Int,
        now: Long,
    ) {
        if (currentSeq == seq) return
        if (arrivalNanos != 0L && currentSeq == seq + 1) {
            val delta = now - arrivalNanos
            if (delta in MIN_PERIOD_NANOS..MAX_PERIOD_NANOS) {
                periodNanos = (periodNanos + delta) / 2f
            }
        }
        seq = currentSeq
        arrivalNanos = now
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
    val lastIndex = trace.size - 1
    // Ease the newest sample's height in as it scrolls, so a fresh value slides up from the
    // previous one instead of popping to full height at the right edge each ~100 ms update.
    val leadValue = trace[lastIndex - 1] + (trace[lastIndex] - trace[lastIndex - 1]) * scroll

    fun x(index: Int) = offset + step * index

    fun y(score: Float) = size.height * (1f - score.coerceIn(0f, 1f))

    val line =
        Path().apply {
            trace.forEachIndexed { index, score ->
                val py = if (index == lastIndex) y(leadValue) else y(score)
                if (index == 0) moveTo(x(index), py) else lineTo(x(index), py)
            }
        }
    drawPath(line, color = color, style = Stroke(width = 2.5f, cap = StrokeCap.Round))
    // A dot rides the eased leading edge, so the live level is always visible.
    drawCircle(color = color, radius = LEADING_DOT_RADIUS, center = Offset(x(lastIndex), y(leadValue)))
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

/** Requested render rate for the animating trace, so an LTPO display does not cap it at 60 Hz. */
private const val HIGH_FRAME_RATE = 120f

private const val GRAPH_HEIGHT = 140
private const val FLASH_MILLIS = 600
private const val FLASH_MAX_ALPHA = 0.35f
private const val LEADING_DOT_RADIUS = 5f

/** Seed and bounds for the measured inter-score interval in nanoseconds (~100 ms frames). */
private const val DEFAULT_PERIOD_NANOS = 100_000_000L
private const val MIN_PERIOD_NANOS = 60_000_000L
private const val MAX_PERIOD_NANOS = 180_000_000L

/** Stretch the scroll pace slightly past the measured period so it never saturates and freezes at
 * the shifted position between steady scores; the resulting sub-pixel lag is imperceptible. */
private const val SCROLL_STRETCH = 1.08f
