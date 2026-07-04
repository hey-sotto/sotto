// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.projects

import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.doyledit.sotto.projects.Project

/** The label shown for the project-less "Recent" bucket (a `null` selection). */
private const val RECENT_LABEL = "Recent"

/**
 * The project selector: a horizontally scrolling row of chips, one per project plus a
 * leading "Recent" chip for the project-less bucket. Tapping a chip selects that
 * bucket, which the [com.doyledit.sotto.chat.ConversationViewModel] resolves to the
 * bucket's conversation history. A pure function of its inputs, with no ViewModel
 * dependency.
 *
 * @param projects the selectable projects, most recent first.
 * @param selectedId the active project id, or `null` for the "Recent" bucket.
 * @param onSelect invoked with the chosen project id (`null` for "Recent").
 * @param modifier the layout modifier for the row.
 */
@Composable
fun ProjectBar(
    projects: List<Project>,
    selectedId: String?,
    onSelect: (String?) -> Unit,
    modifier: Modifier = Modifier,
) {
    Row(
        modifier =
            modifier
                .fillMaxWidth()
                .horizontalScroll(rememberScrollState())
                .padding(horizontal = 12.dp, vertical = 8.dp),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        ProjectChip(
            label = RECENT_LABEL,
            selected = selectedId == null,
            onClick = { onSelect(null) },
        )
        for (project in projects) {
            ProjectChip(
                label = project.name,
                selected = selectedId == project.id,
                onClick = { onSelect(project.id) },
            )
        }
    }
}

@Composable
private fun ProjectChip(
    label: String,
    selected: Boolean,
    onClick: () -> Unit,
) {
    FilterChip(
        selected = selected,
        onClick = onClick,
        label = { Text(text = label) },
    )
}
