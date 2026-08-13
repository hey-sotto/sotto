// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.enrollment

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.State
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import com.doyledit.sotto.ui.a11y.sottoHeading
import com.doyledit.sotto.ui.theme.Amber
import com.doyledit.sotto.ui.theme.OutlineDim

// The shared building blocks of the wake-word enrollment screens (issue #390), matching the
// onboarding flow's centered, icon-led style so the two feel like one product.

/** A circular icon badge, the visual anchor of each phase. */
@Composable
internal fun PhaseBadge(
    icon: ImageVector,
    tint: Color,
) {
    Surface(shape = CircleShape, color = MaterialTheme.colorScheme.primaryContainer, modifier = Modifier.size(72.dp)) {
        Box(contentAlignment = Alignment.Center) {
            Icon(icon, contentDescription = null, tint = tint, modifier = Modifier.size(36.dp))
        }
    }
}

/** The Fraunces display heading, centered. */
@Composable
internal fun Heading(text: String) {
    Text(
        text,
        style = MaterialTheme.typography.headlineMedium,
        color = MaterialTheme.colorScheme.onSurface,
        textAlign = TextAlign.Center,
        modifier = Modifier.sottoHeading(),
    )
}

/** Centered body copy, held to a comfortable measure. */
@Composable
internal fun Body(text: String) {
    Text(
        text,
        style = MaterialTheme.typography.bodyLarge,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
        textAlign = TextAlign.Center,
        modifier = Modifier.widthIn(max = 420.dp),
    )
}

/** A soft rounded note (a caveat, a warning). */
@Composable
internal fun Note(
    text: String,
    tint: Color = MaterialTheme.colorScheme.onSurfaceVariant,
) {
    Surface(
        shape = RoundedCornerShape(12.dp),
        color = MaterialTheme.colorScheme.surfaceContainerHigh,
        modifier = Modifier.widthIn(max = 420.dp),
    ) {
        Text(
            text,
            style = MaterialTheme.typography.bodySmall,
            color = tint,
            textAlign = TextAlign.Center,
            modifier = Modifier.padding(horizontal = 14.dp, vertical = 10.dp),
        )
    }
}

/** A row of dots that fill as utterances are captured. */
@Composable
internal fun CaptureProgress(
    captured: Int,
    target: Int,
) {
    Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
        repeat(target) { i ->
            Box(
                Modifier
                    .size(12.dp)
                    .clip(CircleShape)
                    .background(if (i < captured) Amber else OutlineDim),
            )
        }
    }
}

/** The live oscilloscope, framed as a card. Takes the fast graph data as a [State] so the card and
 * everything above it does not recompose on every score (the graph reads it in its draw phase). */
@Composable
internal fun GraphCard(
    graph: State<GraphFrame>,
    threshold: Float,
    flashAt: Long?,
) {
    Surface(
        shape = RoundedCornerShape(16.dp),
        color = MaterialTheme.colorScheme.surfaceContainerLow,
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(Modifier.padding(12.dp)) {
            OscilloscopeGraph(graph = graph, threshold = threshold, flashAt = flashAt)
        }
    }
}
