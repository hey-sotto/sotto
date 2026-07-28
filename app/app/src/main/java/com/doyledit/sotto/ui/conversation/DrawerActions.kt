// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import androidx.compose.material3.DrawerState
import androidx.compose.material3.ExperimentalMaterial3Api
import com.doyledit.sotto.chat.ConversationIntent
import com.doyledit.sotto.chat.ConversationViewModel
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.launch

/** The drawer's navigation and chat-management callbacks. */
data class DrawerActions(
    val onSelectChat: (String) -> Unit,
    val onNewChat: () -> Unit,
    val onDeleteChat: (String) -> Unit,
    val onRenameChat: (String, String) -> Unit,
    val onOpenTools: () -> Unit,
    val onOpenSettings: () -> Unit,
)

/**
 * Wires the drawer's actions to the ViewModel. Opening a chat or starting a new one
 * closes the drawer as a side effect; delete and rename leave it open so the user can
 * keep managing the list.
 */
@OptIn(ExperimentalMaterial3Api::class)
fun drawerActions(
    scope: CoroutineScope,
    drawerState: DrawerState,
    viewModel: ConversationViewModel,
    onOpenTools: () -> Unit,
    onOpenSettings: () -> Unit,
): DrawerActions =
    DrawerActions(
        onSelectChat = {
            scope.launch { drawerState.close() }
            viewModel.onIntent(ConversationIntent.SelectChat(it))
        },
        onNewChat = {
            scope.launch { drawerState.close() }
            viewModel.onIntent(ConversationIntent.NewChat)
        },
        onDeleteChat = { viewModel.onIntent(ConversationIntent.DeleteChat(it)) },
        onRenameChat = { id, title -> viewModel.onIntent(ConversationIntent.RenameChat(id, title)) },
        onOpenTools = {
            scope.launch { drawerState.close() }
            onOpenTools()
        },
        onOpenSettings = {
            scope.launch { drawerState.close() }
            onOpenSettings()
        },
    )
