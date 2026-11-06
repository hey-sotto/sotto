// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.KeyboardArrowRight
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.Circle
import androidx.compose.material.icons.filled.Folder
import androidx.compose.material.icons.filled.KeyboardArrowDown
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material.icons.filled.Tune
import androidx.compose.material3.DrawerState
import androidx.compose.material3.DrawerValue
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalDrawerSheet
import androidx.compose.material3.NavigationDrawerItem
import androidx.compose.material3.NavigationDrawerItemDefaults
import androidx.compose.material3.Text
import androidx.compose.material3.rememberDrawerState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.snapshotFlow
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import com.doyledit.sotto.chat.Chat
import com.doyledit.sotto.projects.ProjectInfo
import com.doyledit.sotto.transport.LinkStatus
import com.doyledit.sotto.ui.a11y.SpokenText
import com.doyledit.sotto.ui.a11y.readsAs
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.filter

/**
 * The navigation drawer behind the menu button, laid out like the Claude app: the SOTTO
 * wordmark, a prominent New chat action, the core areas (tools and permissions), then the
 * chats owned by the Mac in three sections (Pinned, Projects with a collapsible group per
 * project, and Recents), the Voice commands row that opens the hidden voice chats, and a
 * footer with the Mac link status and settings. Each chat row manages its own chat through
 * its menu. The sections come from the pure [drawerSections] presenter.
 */
@Composable
fun ConversationDrawer(
    chats: List<Chat>,
    projects: List<ProjectInfo>,
    selectedChatId: String?,
    linkStatus: LinkStatus,
    actions: DrawerActions,
) {
    val sections = remember(chats, projects) { drawerSections(chats, projects) }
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
            ChatSections(
                sections = sections,
                projects = projects,
                selectedChatId = selectedChatId,
                actions = actions,
                modifier = Modifier.weight(1f),
            )
            VoiceCommandsRow(count = sections.voiceCount, onOpen = actions.onOpenVoiceCommands)
            HorizontalDivider(modifier = Modifier.padding(vertical = 8.dp))
            DrawerFooter(linkStatus = linkStatus, onOpenSettings = actions.onOpenSettings)
        }
    }
}

/**
 * The conversation's closed drawer state, which reports each time the drawer starts to open,
 * by the menu button or by a swipe alike, so the drawer can re-read what it shows. Watching the
 * drawer's target value rather than wiring the call sites catches both, once per opening.
 *
 * Arguments:
 *     onOpen: Called once per opening.
 *
 * Returns: The drawer state to hand the modal drawer.
 */
@Composable
fun rememberWatchedDrawerState(onOpen: () -> Unit): DrawerState {
    val drawerState = rememberDrawerState(DrawerValue.Closed)
    val latest by rememberUpdatedState(onOpen)
    LaunchedEffect(drawerState) {
        snapshotFlow { drawerState.targetValue }
            .distinctUntilChanged()
            .filter { it == DrawerValue.Open }
            .collect { latest() }
    }
    return drawerState
}

@Composable
private fun DrawerHeader() {
    // The wordmark is styled all-caps; spoken it has to be the name, not six letters.
    Text(
        "SOTTO",
        style = MaterialTheme.typography.headlineSmall,
        modifier =
            Modifier
                .padding(start = 16.dp, top = 12.dp, bottom = 12.dp)
                .readsAs("Sotto", heading = true),
    )
}

/** The scrolling chat list: Pinned, then Projects, then Recents. */
@Composable
private fun ChatSections(
    sections: DrawerSections,
    projects: List<ProjectInfo>,
    selectedChatId: String?,
    actions: DrawerActions,
    modifier: Modifier = Modifier,
) {
    // Each project starts collapsed unless it holds the open chat; the owner's taps then win.
    val expanded = remember { mutableStateMapOf<String, Boolean>() }
    val row: @Composable (Chat, Dp) -> Unit = { chat, indent ->
        ChatRow(
            chat = chat,
            selected = chat.id == selectedChatId,
            menu = chatMenu(chat, projects),
            onSelect = { actions.onSelectChat(chat.id) },
            onAction = { actions.onChatAction(chat.id, it) },
            indent = indent,
        )
    }
    Column(modifier = modifier.verticalScroll(rememberScrollState())) {
        if (sections.pinned.isNotEmpty()) {
            SectionHeader("PINNED", spoken = "Pinned")
            for (chat in sections.pinned) row(chat, 0.dp)
        }
        if (sections.projects.isNotEmpty()) {
            SectionHeader("PROJECTS", spoken = "Projects")
            for (group in sections.projects) {
                val id = group.project.id
                val open = expanded[id] ?: group.chats.any { it.id == selectedChatId }
                ProjectHeader(group = group, expanded = open, onToggle = { expanded[id] = !open })
                if (open) {
                    if (group.chats.isEmpty()) {
                        EmptyLine("No chats in this project yet.", indent = 24.dp)
                    }
                    for (chat in group.chats) row(chat, 24.dp)
                }
            }
        }
        // Spoken as a word, not as an initialism: TalkBack reads an all-caps token letter by
        // letter ("R E C E N T S"), which the visual smallcaps styling does not intend.
        SectionHeader("RECENTS", spoken = "Recents")
        if (sections.recents.isEmpty()) {
            val empty = sections.pinned.isEmpty() && sections.projects.all { it.chats.isEmpty() }
            EmptyLine(if (empty) "No chats yet. Start one with New chat." else "No other chats.")
        }
        for (chat in sections.recents) row(chat, 0.dp)
    }
}

@Composable
private fun SectionHeader(
    label: String,
    spoken: String,
) {
    Text(
        label,
        style = MaterialTheme.typography.labelMedium,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
        modifier =
            Modifier
                .padding(start = 16.dp, top = 8.dp, bottom = 8.dp)
                .readsAs(spoken, heading = true),
    )
}

@Composable
private fun EmptyLine(
    text: String,
    indent: Dp = 0.dp,
) {
    Text(
        text,
        style = MaterialTheme.typography.bodyMedium,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
        modifier = Modifier.padding(start = 16.dp + indent, end = 16.dp, top = 8.dp, bottom = 8.dp),
    )
}

/** A project's collapsible header: a folder, its name, and an arrow that shows the state. */
@Composable
private fun ProjectHeader(
    group: ProjectGroup,
    expanded: Boolean,
    onToggle: () -> Unit,
) {
    Row(
        verticalAlignment = Alignment.CenterVertically,
        modifier =
            Modifier
                .fillMaxWidth()
                .clickable(role = Role.Button, onClick = onToggle)
                .padding(start = 16.dp, end = 12.dp, top = 10.dp, bottom = 10.dp)
                .readsAs(
                    SpokenText.projectGroup(group.project.name, group.chats.size),
                    role = Role.Button,
                    state = SpokenText.expansion(expanded),
                ),
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Icon(Icons.Filled.Folder, contentDescription = null, tint = MaterialTheme.colorScheme.onSurfaceVariant)
        Text(
            group.project.name,
            style = MaterialTheme.typography.bodyLarge,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
            modifier = Modifier.weight(1f),
        )
        Icon(
            if (expanded) Icons.Filled.KeyboardArrowDown else Icons.AutoMirrored.Filled.KeyboardArrowRight,
            contentDescription = null,
            tint = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
}

/** The collapsed row that opens the hidden voice chats: its name, their count, a chevron. */
@Composable
private fun VoiceCommandsRow(
    count: Int,
    onOpen: () -> Unit,
) {
    Row(
        verticalAlignment = Alignment.CenterVertically,
        modifier =
            Modifier
                .fillMaxWidth()
                .clickable(role = Role.Button, onClick = onOpen)
                .padding(start = 16.dp, end = 12.dp, top = 12.dp, bottom = 12.dp)
                .readsAs(SpokenText.voiceCommands(count), role = Role.Button),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Text("Voice commands", style = MaterialTheme.typography.bodyLarge, modifier = Modifier.weight(1f))
        Text(
            count.toString(),
            style = MaterialTheme.typography.bodyMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        Icon(
            Icons.AutoMirrored.Filled.KeyboardArrowRight,
            contentDescription = null,
            tint = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
}

/** The pinned footer: the live Mac link status on the left, the settings gear on the right. */
@Composable
private fun DrawerFooter(
    linkStatus: LinkStatus,
    onOpenSettings: () -> Unit,
) {
    // The dot reflects the real link: teal (connected/safe) when online, muted while
    // connecting, coral (the sensitive/error tone) when offline. It used to be a
    // hardcoded amber dot next to a literal "Connected", which lied whenever the phone
    // was connecting, offline, or unpaired.
    val dotColor =
        when (linkStatus) {
            LinkStatus.Online -> MaterialTheme.colorScheme.secondary
            LinkStatus.Connecting -> MaterialTheme.colorScheme.onSurfaceVariant
            LinkStatus.Offline -> MaterialTheme.colorScheme.error
        }
    Row(
        modifier = Modifier.fillMaxWidth().padding(start = 16.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        Icon(
            Icons.Filled.Circle,
            contentDescription = null,
            tint = dotColor,
            modifier = Modifier.size(10.dp),
        )
        Text(
            drawerLinkLabel(linkStatus),
            style = MaterialTheme.typography.bodyMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier.weight(1f).readsAs(SpokenText.linkStatus(linkStatus)),
        )
        IconButton(onClick = onOpenSettings) {
            Icon(Icons.Filled.Settings, contentDescription = "Settings")
        }
    }
}

/**
 * The short footer label for a link state. Pure, so the words TalkBack-adjacent UI shows are
 * pinned by a test rather than left to a literal string that ignores the real status.
 *
 * Arguments:
 *     status: The current Mac link state.
 *
 * Returns: A short label for the drawer footer.
 */
internal fun drawerLinkLabel(status: LinkStatus): String =
    when (status) {
        LinkStatus.Online -> "Connected"
        LinkStatus.Connecting -> "Connecting…"
        LinkStatus.Offline -> "Offline"
    }
