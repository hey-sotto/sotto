// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Psychology
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.unit.dp
import com.doyledit.sotto.ui.a11y.SpokenText
import com.doyledit.sotto.ui.a11y.readsAs

/**
 * The "Think harder" toggle: a filter-chip style pill (icon and a short "Think" label) that is
 * filled while the next typed message will ask the model to think first. It reads as one switch
 * with its on or off state. The click and enabled state are set before the spoken semantics so
 * TalkBack can still activate it.
 */
@Composable
internal fun ThinkToggle(
    on: Boolean,
    enabled: Boolean,
    onClick: () -> Unit,
) {
    val colors = MaterialTheme.colorScheme
    val spoken = if (on) SpokenText.THINK_HARDER_ON else SpokenText.THINK_HARDER_OFF
    Surface(
        shape = CircleShape,
        color = if (on) colors.primary else colors.surfaceContainerHighest,
        contentColor = if (on) colors.onPrimary else colors.onSurfaceVariant,
        modifier =
            Modifier
                .heightIn(min = 48.dp)
                .clip(CircleShape)
                .clickable(enabled = enabled, role = Role.Switch, onClick = onClick)
                .readsAs(SpokenText.THINK_HARDER, role = Role.Switch, state = spoken),
    ) {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(4.dp),
            modifier = Modifier.heightIn(min = 48.dp).padding(horizontal = 12.dp),
        ) {
            Icon(Icons.Filled.Psychology, contentDescription = null)
            Text("Think", style = MaterialTheme.typography.labelLarge)
        }
    }
}
