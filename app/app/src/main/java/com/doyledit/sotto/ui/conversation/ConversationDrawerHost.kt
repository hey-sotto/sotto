// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import androidx.compose.material3.DrawerState
import androidx.compose.material3.DrawerValue
import androidx.compose.material3.rememberDrawerState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.State
import androidx.compose.runtime.derivedStateOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.snapshotFlow
import com.doyledit.sotto.chat.ConversationIntent
import com.doyledit.sotto.chat.ConversationUiState
import com.doyledit.sotto.chat.ConversationViewModel
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.filter

// The conversation's drawer as the screen holds it: its watched state, its remembered actions,
// whether it is showing, and the call that hands it the conversation's state.

/**
 * The drawer for the conversation's [state], with a failed drawer action shown while it is open
 * ([ConversationDrawerHost.showing]). Only the state's own fields reach the drawer, so a streamed
 * reply (which changes none of them) skips it.
 */
@Composable
fun ConversationDrawer(
    state: ConversationUiState,
    drawer: ConversationDrawerHost,
) = ConversationDrawer(
    chats = state.chats,
    projects = state.drawerProjects,
    selectedChatId = state.selectedChatId,
    linkStatus = state.linkStatus,
    actions = drawer.actions,
    actionError = state.actionError.takeIf { drawer.showing },
)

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

/**
 * The conversation's drawer: its state, its actions, and whether it is showing.
 *
 * @property state the modal drawer's state ([rememberWatchedDrawerState]).
 * @property actions the drawer's callbacks, built once: a fresh instance per composition would
 *     recompose the whole drawer with every streamed token, since it is composed while closed.
 */
class ConversationDrawerHost(
    val state: DrawerState,
    val actions: DrawerActions,
    private val showingState: State<Boolean>,
) {
    /**
     * Whether the drawer is open or opening. A failed drawer action shows where the owner is
     * looking: inside the drawer while this is true (the conversation's banner sits behind its
     * scrim), in the conversation otherwise. Never both, so a screen reader hears it once.
     */
    val showing: Boolean
        get() = showingState.value
}

/**
 * Remember the conversation's drawer: a watched drawer state that re-reads the lists each time
 * it opens ([ConversationIntent.DrawerOpened]), and the actions wired to [viewModel].
 *
 * Arguments:
 *     viewModel: The conversation the drawer acts on.
 *     navigation: Where the drawer can take the owner.
 *
 * Returns: The drawer's state, actions and visibility.
 */
@Composable
fun rememberConversationDrawer(
    viewModel: ConversationViewModel,
    navigation: DrawerNavigation,
): ConversationDrawerHost {
    val drawerState = rememberWatchedDrawerState { viewModel.onIntent(ConversationIntent.DrawerOpened) }
    val scope = rememberCoroutineScope()
    return remember(drawerState, scope, viewModel, navigation) {
        ConversationDrawerHost(
            state = drawerState,
            actions = drawerActions(scope, drawerState, viewModel, navigation),
            showingState = derivedStateOf { drawerState.isOpen || drawerState.targetValue == DrawerValue.Open },
        )
    }
}
