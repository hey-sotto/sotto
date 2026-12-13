// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.AutoAwesome
import androidx.compose.material.icons.filled.Build
import androidx.compose.material.icons.filled.CheckCircle
import androidx.compose.material.icons.filled.Description
import androidx.compose.material.icons.filled.ExpandLess
import androidx.compose.material.icons.filled.ExpandMore
import androidx.compose.material.icons.filled.Psychology
import androidx.compose.material.icons.outlined.Circle
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.doyledit.sotto.chat.ActivityItem
import com.doyledit.sotto.chat.ActivityState
import com.doyledit.sotto.ui.a11y.SpokenText
import com.doyledit.sotto.ui.a11y.decorative
import com.doyledit.sotto.ui.a11y.readsAs

private const val PULSE_LOW = 0.45f
private const val PULSE_MS = 900

/**
 * The agent activity above a reply: one collapsed line (see [headerLine]) that expands into a
 * row per step. Only the header is a polite live region, so TalkBack announces the line and
 * never each row. The header is a single line, so an update never moves the reply below it.
 *
 * Arguments:
 *     items: The turn's steps in first-seen order.
 *     live: Whether the turn is still streaming (present tense, pulsing icon).
 *     failed: Whether the turn ended in an error; with no step to name it reads "Did not finish".
 *     expanded: Whether the rows are showing.
 *     onToggle: Flips [expanded]; the state is held by the caller, per message.
 */
@Composable
internal fun ActivityHeader(
    items: List<ActivityItem>,
    live: Boolean,
    expanded: Boolean,
    onToggle: () -> Unit,
    failed: Boolean = false,
) {
    if (!hasHeader(items, live = live, failed = failed)) return
    // A settled turn answered by the phone alone has only the served item; its label is the line.
    val line = displayLine(items, live, failed)
    val lineColor =
        if (line == FAILED_LINE) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurfaceVariant
    val failedSteps = failedCount(items)
    val suffix = if (live) null else settledSuffix(items)
    Column(modifier = Modifier.fillMaxWidth()) {
        Row(
            modifier =
                Modifier
                    .fillMaxWidth()
                    .heightIn(min = 48.dp)
                    .semantics { liveRegion = LiveRegionMode.Polite }
                    .clickable(role = Role.Button, onClick = onToggle)
                    .readsAs(
                        SpokenText.activityHeader(line, failedSteps),
                        role = Role.Button,
                        state = SpokenText.expansion(expanded),
                    ),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            HeaderIcon(headerIconFor(items, live, failed), live)
            Text(
                text = line,
                style = MaterialTheme.typography.labelLarge,
                color = lineColor,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f),
            )
            if (suffix != null) {
                Text(suffix, style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.error)
            }
            Icon(
                imageVector = if (expanded) Icons.Filled.ExpandLess else Icons.Filled.ExpandMore,
                contentDescription = null,
                tint = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        if (expanded) {
            visibleRows(items, live).forEach { item -> ActivityRow(item) }
        }
    }
}

@Composable
private fun HeaderIcon(
    glyph: HeaderGlyph,
    live: Boolean,
) {
    val pulse =
        rememberInfiniteTransition(label = "activity").animateFloat(
            initialValue = PULSE_LOW,
            targetValue = 1f,
            animationSpec = infiniteRepeatable(tween(PULSE_MS, easing = LinearEasing), RepeatMode.Reverse),
            label = "pulse",
        )
    val alpha = if (live) pulse.value else 1f
    val tint = if (glyph.failed) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.primary
    Icon(
        imageVector = glyph.icon.vector(),
        contentDescription = null,
        tint = tint.copy(alpha = alpha),
        modifier = Modifier.size(20.dp).decorative(),
    )
}

/** The glyph for a row; [ActivityIcon.Neutral] is a plain ring, neither success nor failure. */
private fun ActivityIcon.vector(): ImageVector =
    when (this) {
        ActivityIcon.Tool -> Icons.Filled.Build
        ActivityIcon.Context -> Icons.Filled.Description
        ActivityIcon.Thinking -> Icons.Filled.Psychology
        ActivityIcon.Served -> Icons.Filled.CheckCircle
        ActivityIcon.Neutral -> Icons.Outlined.Circle
        ActivityIcon.Working -> Icons.Filled.AutoAwesome
    }

@Composable
private fun ActivityRow(item: ActivityItem) {
    var open by rememberSaveable(item.id) { mutableStateOf(false) }
    val detail = item.detail?.takeIf { it.isNotBlank() }
    val failed = item.state == ActivityState.Failed
    val quiet = MaterialTheme.colorScheme.onSurfaceVariant
    val tint = if (failed) MaterialTheme.colorScheme.error else quiet
    Column(modifier = Modifier.fillMaxWidth().padding(start = 28.dp)) {
        Row(
            modifier =
                Modifier
                    .fillMaxWidth()
                    .heightIn(min = 48.dp)
                    .then(if (detail != null) Modifier.clickable(role = Role.Button) { open = !open } else Modifier),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Icon(iconFor(item).vector(), contentDescription = null, tint = tint, modifier = Modifier.size(18.dp))
            Column(modifier = Modifier.weight(1f).padding(vertical = 4.dp)) {
                Text(item.label, style = MaterialTheme.typography.bodyMedium, color = tint)
                item.summary?.takeIf { it.isNotBlank() }?.let {
                    Text(it, style = MaterialTheme.typography.bodySmall, color = quiet)
                }
            }
            elapsedText(item)?.let {
                Text(it, style = MaterialTheme.typography.labelSmall, color = quiet)
            }
            // Every row reserves the chevron's width so the times form one column.
            Box(modifier = Modifier.size(24.dp)) {
                if (detail != null) {
                    Icon(
                        imageVector = if (open) Icons.Filled.ExpandLess else Icons.Filled.ExpandMore,
                        contentDescription = null,
                        tint = quiet,
                    )
                }
            }
        }
        if (open && detail != null) ActivityDetail(detail)
    }
}
