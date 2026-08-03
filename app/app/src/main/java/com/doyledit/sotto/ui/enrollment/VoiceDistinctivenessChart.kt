// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.enrollment

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.unit.dp
import com.doyledit.sotto.ui.theme.Amber
import com.doyledit.sotto.ui.theme.Ink1
import com.doyledit.sotto.ui.theme.Muted
import com.doyledit.sotto.ui.theme.Teal
import com.doyledit.sotto.voice.enroll.VoiceDistinctiveness
import kotlin.math.max

/**
 * A small distribution chart of how the enrolled voice sits against the reference voices (issue
 * #390): the crowd of other voices as a histogram, the owner's own similarity marked apart from
 * it, and the acceptance cutoff between them. It makes distinctiveness legible and keeps the
 * feature honest, a Weak enrollment shows the owner overlapping the crowd rather than clear of it.
 *
 * Arguments:
 *     distinctiveness: The assessment, including the per-reference scores to plot.
 *     modifier: Layout modifier.
 */
@Composable
fun VoiceDistinctivenessChart(
    distinctiveness: VoiceDistinctiveness,
    modifier: Modifier = Modifier,
) {
    val refs = distinctiveness.referenceScores
    val lo = minOf(refs.minOrNull() ?: 0f, distinctiveness.recommendedThreshold, 0f) - 0.05f
    val hi = 1.0f
    Column(modifier, verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Canvas(
            Modifier
                .fillMaxWidth()
                .height(CHART_HEIGHT.dp)
                .clip(RoundedCornerShape(8.dp)),
        ) {
            drawChart(refs, distinctiveness.selfConsistency, distinctiveness.recommendedThreshold, lo, hi)
        }
        Row(horizontalArrangement = Arrangement.spacedBy(16.dp)) {
            LegendDot(Muted, "Other voices")
            LegendDot(Amber, "You")
            LegendDot(Teal, "Wakes above here")
        }
    }
}

private fun DrawScope.drawChart(
    refs: FloatArray,
    you: Float,
    threshold: Float,
    lo: Float,
    hi: Float,
) {
    drawRect(color = Ink1)

    fun x(value: Float): Float = ((value - lo) / (hi - lo)).coerceIn(0f, 1f) * size.width

    // The reference voices as a histogram along the bottom.
    val counts = IntArray(BINS)
    for (s in refs) {
        val bin = (((s - lo) / (hi - lo)) * BINS).toInt().coerceIn(0, BINS - 1)
        counts[bin]++
    }
    val peak = max(1, counts.max())
    val binW = size.width / BINS
    for (i in 0 until BINS) {
        if (counts[i] == 0) continue
        val h = size.height * 0.82f * (counts[i].toFloat() / peak)
        drawRect(
            color = Muted.copy(alpha = 0.55f),
            topLeft = Offset(i * binW + binW * 0.1f, size.height - h),
            size = Size(binW * 0.8f, h),
        )
    }

    // The acceptance cutoff, and the shaded region to its right (what wakes Sotto).
    val tx = x(threshold)
    drawRect(color = Teal.copy(alpha = 0.10f), topLeft = Offset(tx, 0f), size = Size(size.width - tx, size.height))
    drawLine(Teal, Offset(tx, 0f), Offset(tx, size.height), strokeWidth = 2f)

    // The owner: a bright line and a marker dot, sitting apart from the crowd when distinct.
    val yx = x(you)
    drawLine(Amber, Offset(yx, 0f), Offset(yx, size.height), strokeWidth = 3f)
    drawCircle(Amber, radius = 7f, center = Offset(yx, size.height * 0.18f))
    drawCircle(Ink1, radius = 3f, center = Offset(yx, size.height * 0.18f), style = Stroke(width = 2f))
}

@Composable
private fun LegendDot(
    color: Color,
    label: String,
) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        Spacer(
            Modifier
                .size(10.dp)
                .clip(CircleShape)
                .background(color),
        )
        Spacer(Modifier.size(6.dp))
        Text(label, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
    }
}

private const val CHART_HEIGHT = 120
private const val BINS = 30
