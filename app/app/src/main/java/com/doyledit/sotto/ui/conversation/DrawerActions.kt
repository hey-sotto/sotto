// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import androidx.compose.material3.DrawerState
import androidx.compose.material3.ExperimentalMaterial3Api
import com.doyledit.sotto.chat.ConversationIntent
import com.doyledit.sotto.chat.ConversationViewModel
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.launch

/** The drawer's navigation callbacks, each closing the drawer as a side effect. */
data class DrawerActions(
    val onSelectProject: (String?) -> Unit,
    val onNewChat: () -> Unit,
    val onOpenTools: () -> Unit,
    val onOpenSettings: () -> Unit,
)

/** Wires the drawer's actions to close it, then select a project or open another screen. */
@OptIn(ExperimentalMaterial3Api::class)
fun drawerActions(
    scope: CoroutineScope,
    drawerState: DrawerState,
    viewModel: ConversationViewModel,
    onOpenTools: () -> Unit,
    onOpenSettings: () -> Unit,
): DrawerActions =
    DrawerActions(
        onSelectProject = {
            scope.launch { drawerState.close() }
            viewModel.onIntent(ConversationIntent.SelectProject(it))
        },
        onNewChat = {
            scope.launch { drawerState.close() }
            viewModel.onIntent(ConversationIntent.NewChat)
        },
        onOpenTools = {
            scope.launch { drawerState.close() }
            onOpenTools()
        },
        onOpenSettings = {
            scope.launch { drawerState.close() }
            onOpenSettings()
        },
    )
