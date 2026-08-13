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
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.doyledit.sotto.chat.Chat
import com.doyledit.sotto.transport.LinkStatus
import com.doyledit.sotto.ui.a11y.SpokenText
import com.doyledit.sotto.ui.a11y.readsAs

/**
 * The navigation drawer behind the ☰, laid out like the Claude app: the SOTTO wordmark,
 * a prominent New chat action, the core areas (tools and permissions), then the recent
 * conversations (real chats owned by the Mac), with the Mac link status and settings
 * pinned in a footer. Each recent row manages its own chat (open, rename, delete).
 */
@Composable
fun ConversationDrawer(
    chats: List<Chat>,
    selectedChatId: String?,
    linkStatus: LinkStatus,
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
                chats = chats,
                selectedChatId = selectedChatId,
                actions = actions,
                modifier = Modifier.weight(1f),
            )
            HorizontalDivider(modifier = Modifier.padding(vertical = 8.dp))
            DrawerFooter(linkStatus = linkStatus, onOpenSettings = actions.onOpenSettings)
        }
    }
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

/** The recent conversations: the real chats owned by the Mac, most recent first. */
@Composable
private fun RecentsList(
    chats: List<Chat>,
    selectedChatId: String?,
    actions: DrawerActions,
    modifier: Modifier = Modifier,
) {
    Column(modifier = modifier.verticalScroll(rememberScrollState())) {
        // Spoken as a word, not as an initialism: TalkBack reads an all-caps token letter by
        // letter ("R E C E N T S"), which the visual smallcaps styling does not intend.
        Text(
            "RECENTS",
            style = MaterialTheme.typography.labelMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            modifier =
                Modifier
                    .padding(start = 16.dp, top = 4.dp, bottom = 8.dp)
                    .readsAs("Recents", heading = true),
        )
        if (chats.isEmpty()) {
            Text(
                "No chats yet. Start one with New chat.",
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.padding(horizontal = 16.dp, vertical = 8.dp),
            )
        }
        for (chat in chats) {
            ChatRow(
                title = chat.title,
                selected = chat.id == selectedChatId,
                onSelect = { actions.onSelectChat(chat.id) },
                onDelete = { actions.onDeleteChat(chat.id) },
                onRename = { actions.onRenameChat(chat.id, it) },
            )
        }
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
