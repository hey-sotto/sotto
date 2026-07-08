// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.Circle
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material.icons.filled.Tune
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalDrawerSheet
import androidx.compose.material3.NavigationDrawerItem
import androidx.compose.material3.NavigationDrawerItemDefaults
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.unit.dp
import com.doyledit.sotto.projects.Project

/**
 * The navigation drawer behind the ☰, laid out like the Claude app: the SOTTO wordmark,
 * a prominent New chat action, the core areas (tools and permissions), then the recent
 * conversations (the project buckets), with the Mac link status and settings pinned in a
 * footer. This is where projects live, per the design's chat-and-projects workspace.
 */
@Composable
fun ConversationDrawer(
    projects: List<Project>,
    selectedProjectId: String?,
    actions: DrawerActions,
) {
    ModalDrawerSheet {
        Column(modifier = Modifier.fillMaxHeight().padding(12.dp)) {
            DrawerHeader()
            NavigationDrawerItem(
                icon = { Icon(Icons.Filled.Add, contentDescription = null) },
                label = { Text("New chat") },
                selected = false,
                colors =
                    NavigationDrawerItemDefaults.colors(
                        unselectedTextColor = MaterialTheme.colorScheme.primary,
                        unselectedIconColor = MaterialTheme.colorScheme.primary,
                    ),
                onClick = actions.onNewChat,
            )
            NavigationDrawerItem(
                icon = { Icon(Icons.Filled.Tune, contentDescription = null) },
                label = { Text("Tools & permissions") },
                selected = false,
                onClick = actions.onOpenTools,
            )
            HorizontalDivider(modifier = Modifier.padding(vertical = 8.dp))
            RecentsList(
                projects = projects,
                selectedProjectId = selectedProjectId,
                onSelectProject = actions.onSelectProject,
                modifier = Modifier.weight(1f),
            )
            HorizontalDivider(modifier = Modifier.padding(vertical = 8.dp))
            DrawerFooter(onOpenSettings = actions.onOpenSettings)
        }
    }
}

@Composable
private fun DrawerHeader() {
    Text(
        "SOTTO",
        style = MaterialTheme.typography.headlineSmall,
        modifier = Modifier.padding(start = 16.dp, top = 12.dp, bottom = 12.dp),
    )
}

/** The recent conversations (the project buckets), scrollable, with the default bucket first. */
@Composable
private fun RecentsList(
    projects: List<Project>,
    selectedProjectId: String?,
    onSelectProject: (String?) -> Unit,
    modifier: Modifier = Modifier,
) {
    Column(modifier = modifier.verticalScroll(rememberScrollState())) {
        Text(
            "RECENTS",
            style = MaterialTheme.typography.labelMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier.padding(start = 16.dp, top = 4.dp, bottom = 8.dp),
        )
        RecentRow(label = "Recent", selected = selectedProjectId == null, onClick = { onSelectProject(null) })
        for (project in projects) {
            RecentRow(
                label = project.name,
                selected = selectedProjectId == project.id,
                onClick = { onSelectProject(project.id) },
            )
        }
    }
}

/** A compact recent-conversation row, tighter than a full NavigationDrawerItem. */
@Composable
private fun RecentRow(
    label: String,
    selected: Boolean,
    onClick: () -> Unit,
) {
    Surface(
        onClick = onClick,
        shape = RoundedCornerShape(8.dp),
        color = if (selected) MaterialTheme.colorScheme.secondaryContainer else Color.Transparent,
        modifier = Modifier.fillMaxWidth(),
    ) {
        Text(
            text = label,
            style = MaterialTheme.typography.bodyLarge,
            color =
                if (selected) {
                    MaterialTheme.colorScheme.onSecondaryContainer
                } else {
                    MaterialTheme.colorScheme.onSurface
                },
            maxLines = 1,
            modifier = Modifier.padding(horizontal = 16.dp, vertical = 10.dp),
        )
    }
}

/** The pinned footer: the Mac link status on the left, the settings gear on the right. */
@Composable
private fun DrawerFooter(onOpenSettings: () -> Unit) {
    Row(
        modifier = Modifier.fillMaxWidth().padding(start = 16.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        Icon(
            Icons.Filled.Circle,
            contentDescription = null,
            tint = MaterialTheme.colorScheme.primary,
            modifier = Modifier.size(10.dp),
        )
        Text(
            "Connected",
            style = MaterialTheme.typography.bodyMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier.weight(1f),
        )
        IconButton(onClick = onOpenSettings) {
            Icon(Icons.Filled.Settings, contentDescription = "Settings")
        }
    }
}
