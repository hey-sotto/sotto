// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import androidx.compose.foundation.layout.padding
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp

/**
 * Names the phone's own smaller model as the author of a reply the Mac could not serve
 * (issue #290).
 *
 * The fallback is only honest if it is visible: an E4B answer carries different authority
 * from a 26B answer with the user's memory and tools behind it, and silently swapping one
 * for the other would misrepresent what the user is reading.
 */
@Composable
internal fun OnDeviceLabel(modifier: Modifier = Modifier) {
    Text(
        text = "Answered on-device, your Mac was unreachable",
        style = MaterialTheme.typography.labelSmall,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
        modifier = modifier.padding(top = 4.dp),
    )
}
