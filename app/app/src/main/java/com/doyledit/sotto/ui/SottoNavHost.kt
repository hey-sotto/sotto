// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui

import androidx.compose.animation.slideInHorizontally
import androidx.compose.animation.slideOutHorizontally
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.rememberNavController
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
