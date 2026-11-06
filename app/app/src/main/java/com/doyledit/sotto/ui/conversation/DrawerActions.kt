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

/**
 * Where the drawer can take the owner, away from the conversation.
 *
 * @property onOpenTools open Tools and permissions.
 * @property onOpenSettings open Settings.
 * @property onOpenVoiceCommands open the Voice commands list.
 * @property onOpenProject open a project's screen by its id.
 */
data class DrawerNavigation(
    val onOpenTools: () -> Unit,
    val onOpenSettings: () -> Unit,
    val onOpenVoiceCommands: () -> Unit,
    val onOpenProject: (String) -> Unit,
)

/**
 * The drawer's chat-management callbacks, and where it can navigate to.
 *
 * @property onSelectChat open a chat.
 * @property onNewChat start a new chat.
 * @property onNewProject create a project with the given name (the drawer keeps open).
 * @property onChatAction apply a chat menu action.
 * @property onRetryAction run the drawer action that failed again (the drawer keeps open).
 * @property onDismissActionError close a failed drawer action's banner.
 * @property navigation leave for another screen; each closes the drawer first.
 */
data class DrawerActions(
    val onSelectChat: (String) -> Unit,
    val onNewChat: () -> Unit,
    val onNewProject: (String) -> Unit,
    val onChatAction: (String, ChatAction) -> Unit,
    val onRetryAction: () -> Unit,
    val onDismissActionError: () -> Unit,
    val navigation: DrawerNavigation,
)

/**
 * Wires the drawer's actions to the ViewModel. Opening a chat, starting a new one, or leaving
 * for another screen closes the drawer as a side effect; a chat's menu actions, creating a
 * project, and a failed action's Retry and Dismiss leave it open, so the user can keep managing
 * the list (and sees the new project, or why a change failed).
 *
 * Build it once per drawer ([androidx.compose.runtime.remember] on these four inputs): a new
 * instance on every composition would make the drawer recompose with each streamed token.
 */
@OptIn(ExperimentalMaterial3Api::class)
fun drawerActions(
    scope: CoroutineScope,
    drawerState: DrawerState,
    viewModel: ConversationViewModel,
    navigation: DrawerNavigation,
): DrawerActions {
    val closing: (() -> Unit) -> () -> Unit = { go ->
        {
            scope.launch { drawerState.close() }
            go()
        }
    }
    return DrawerActions(
        onSelectChat = { id -> closing { viewModel.onIntent(ConversationIntent.SelectChat(id)) }() },
        onNewChat = closing { viewModel.onIntent(ConversationIntent.NewChat) },
        onNewProject = { name -> viewModel.onIntent(ConversationIntent.CreateProject(name)) },
        onChatAction = { id, action -> viewModel.onIntent(chatActionIntent(id, action)) },
        onRetryAction = { viewModel.onIntent(ConversationIntent.RetryAction) },
        onDismissActionError = { viewModel.onIntent(ConversationIntent.DismissActionError) },
        navigation =
            DrawerNavigation(
                onOpenTools = closing(navigation.onOpenTools),
                onOpenSettings = closing(navigation.onOpenSettings),
                onOpenVoiceCommands = closing(navigation.onOpenVoiceCommands),
                onOpenProject = { id -> closing { navigation.onOpenProject(id) }() },
            ),
    )
}
