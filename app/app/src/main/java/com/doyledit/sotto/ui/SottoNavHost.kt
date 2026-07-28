// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui

import androidx.compose.animation.slideInHorizontally
import androidx.compose.animation.slideOutHorizontally
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.navigation.NavController
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.rememberNavController
import com.doyledit.sotto.assist.AssistInvocations
import com.doyledit.sotto.ui.conversation.ConversationScreen
import com.doyledit.sotto.ui.pairing.PairingScreen
import com.doyledit.sotto.ui.settings.SettingsScreen
import com.doyledit.sotto.ui.tools.ToolsScreen

/**
 * The navigation host over the app's core screens (design: chat-and-projects
 * workspace, tools and permissions, settings, pairing). The conversation is home;
 * its ☰ drawer reaches tools and settings, and settings reaches pairing.
 */
@Composable
fun SottoNavHost(modifier: Modifier = Modifier) {
    val navController = rememberNavController()
    AssistRouting(navController)
    NavHost(
        navController = navController,
        startDestination = Route.Conversation.path,
        modifier = modifier,
        // Opaque horizontal slide (a push/pop), so the two screens never overlap-fade and
        // flash both at once the way the default cross-fade does.
        enterTransition = { slideInHorizontally(initialOffsetX = { it }) },
        exitTransition = { slideOutHorizontally(targetOffsetX = { -it / 3 }) },
        popEnterTransition = { slideInHorizontally(initialOffsetX = { -it / 3 }) },
        popExitTransition = { slideOutHorizontally(targetOffsetX = { it }) },
    ) {
        composable(Route.Conversation.path) {
            ConversationScreen(
                onOpenTools = { navController.navigate(Route.Tools.path) },
                onOpenSettings = { navController.navigate(Route.Settings.path) },
            )
        }
        composable(Route.Tools.path) {
            ToolsScreen(onBack = { navController.popBackStack() })
        }
        composable(Route.Settings.path) {
            SettingsScreen(
                onBack = { navController.popBackStack() },
                onPair = { navController.navigate(Route.Pairing.path) },
            )
        }
        composable(Route.Pairing.path) {
            PairingScreen(
                onBack = { navController.popBackStack() },
                onDone = { navController.popBackStack(Route.Conversation.path, inclusive = false) },
            )
        }
    }
}

/**
 * Bring the conversation forward when an assist gesture is waiting (issue #289). Only the
 * conversation claims an invocation ([com.doyledit.sotto.ui.conversation.AssistHandoff]), since
 * it owns the voice loop, so a gesture made while settings or tools is on screen would otherwise
 * sit in the latch and then fire later, when the user happened to navigate back, as a microphone
 * opening out of nowhere. Popping (rather than navigating) reuses the conversation already on
 * the back stack, and does nothing when it is the destination already.
 *
 * Arguments:
 *     navController: The host's controller, popped back to the conversation.
 */
@Composable
private fun AssistRouting(navController: NavController) {
    val pending by AssistInvocations.shared.pending.collectAsStateWithLifecycle()
    LaunchedEffect(pending) {
        if (pending != null) navController.popBackStack(Route.Conversation.path, inclusive = false)
    }
}
