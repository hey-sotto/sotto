// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import androidx.compose.material3.DrawerState
import androidx.compose.material3.ExperimentalMaterial3Api
import com.doyledit.sotto.chat.ConversationIntent
import com.doyledit.sotto.chat.ConversationViewModel
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.launch

/** One action from a chat's menu. */
sealed interface ChatAction {
    /** Keep a hidden voice chat in the list for good. */
    data object Keep : ChatAction

    /** Pin or unpin the chat. */
    data class SetPinned(val pinned: Boolean) : ChatAction

    /** Move the chat into [projectId], or out of every project when it is null. */
    data class Move(val projectId: String?) : ChatAction

    /** Make the chat shared or private. */
    data class SetShared(val shared: Boolean) : ChatAction

    /** Rename the chat. */
    data class Rename(val title: String) : ChatAction

    /** Delete the chat (already confirmed). */
    data object Delete : ChatAction
}

/**
 * The conversation intent a chat menu action becomes.
 *
 * Arguments:
 *     id: The chat the action is for.
 *     action: The action picked from its menu.
 *
 * Returns: The intent to send to the [ConversationViewModel].
 */
fun chatActionIntent(
    id: String,
    action: ChatAction,
): ConversationIntent =
    when (action) {
        ChatAction.Keep -> ConversationIntent.KeepChat(id)
        is ChatAction.SetPinned -> ConversationIntent.PinChat(id, action.pinned)
        is ChatAction.Move -> ConversationIntent.MoveChat(id, action.projectId)
        is ChatAction.SetShared -> ConversationIntent.SetShared(id, action.shared)
        is ChatAction.Rename -> ConversationIntent.RenameChat(id, action.title)
        ChatAction.Delete -> ConversationIntent.DeleteChat(id)
    }

/** Where the drawer can take the owner, away from the conversation. */
data class DrawerNavigation(
    val onOpenTools: () -> Unit,
    val onOpenSettings: () -> Unit,
    val onOpenVoiceCommands: () -> Unit,
)

/** The drawer's navigation and chat-management callbacks. */
data class DrawerActions(
    val onSelectChat: (String) -> Unit,
    val onNewChat: () -> Unit,
    val onChatAction: (String, ChatAction) -> Unit,
    val onOpenTools: () -> Unit,
    val onOpenSettings: () -> Unit,
    val onOpenVoiceCommands: () -> Unit,
)

/**
 * Wires the drawer's actions to the ViewModel. Opening a chat, starting a new one, or leaving
 * for another screen closes the drawer as a side effect; a chat's menu actions leave it open
 * so the user can keep managing the list.
 */
@OptIn(ExperimentalMaterial3Api::class)
fun drawerActions(
    scope: CoroutineScope,
    drawerState: DrawerState,
    viewModel: ConversationViewModel,
    navigation: DrawerNavigation,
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
        onChatAction = { id, action -> viewModel.onIntent(chatActionIntent(id, action)) },
        onOpenTools = {
            scope.launch { drawerState.close() }
            navigation.onOpenTools()
        },
        onOpenSettings = {
            scope.launch { drawerState.close() }
            navigation.onOpenSettings()
        },
        onOpenVoiceCommands = {
            scope.launch { drawerState.close() }
            navigation.onOpenVoiceCommands()
        },
    )
