// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui

import androidx.compose.animation.slideInHorizontally
import androidx.compose.animation.slideOutHorizontally
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.navigation.NavController
import androidx.navigation.NavGraphBuilder
import androidx.navigation.NavType
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.rememberNavController
import androidx.navigation.navArgument
import com.doyledit.sotto.assist.AssistInvocations
import com.doyledit.sotto.ui.conversation.ConversationScreen
import com.doyledit.sotto.ui.conversation.DrawerNavigation
import com.doyledit.sotto.ui.diagnostics.DiagnosticsScreen
import com.doyledit.sotto.ui.enrollment.WakeWordEnrollmentScreen
import com.doyledit.sotto.ui.enrollment.WakeWordStatusScreen
import com.doyledit.sotto.ui.onboarding.OnboardingCompletionStore
import com.doyledit.sotto.ui.onboarding.OnboardingScreen
import com.doyledit.sotto.ui.pairing.PairingScreen
import com.doyledit.sotto.ui.projects.ProjectScreen
import com.doyledit.sotto.ui.projects.ProjectViewModel
import com.doyledit.sotto.ui.projects.conversationIntents
import com.doyledit.sotto.ui.projects.leavesScreen
import com.doyledit.sotto.ui.settings.SettingsScreen
import com.doyledit.sotto.ui.tools.ToolsScreen
import com.doyledit.sotto.ui.voice.VoiceCommandsScreen

/**
 * The navigation host over the app's core screens (design: chat-and-projects workspace,
 * tools and permissions, settings, pairing, and first-run setup). A fresh install starts
 * in onboarding; every launch after that starts on the conversation, whose ☰ drawer reaches
 * tools and settings, and settings reaches pairing.
 *
 * Arguments:
 *     startDestination: The route to open on. Defaults to onboarding until the user has been
 *         through it once (read synchronously, so a returning user never sees the welcome
 *         paint for a frame before the conversation replaces it).
 */
@Composable
fun SottoNavHost(
    modifier: Modifier = Modifier,
    startDestination: String = rememberStartDestination(),
) {
    val navController = rememberNavController()
    // What the project screen leaves for the conversation (open a chat, start one in the
    // project, read the projects again), applied when the conversation is back on screen.
    val handoff = remember { ConversationHandoff() }
    AssistRouting(navController)
    NavHost(
        navController = navController,
        startDestination = startDestination,
        modifier = modifier,
        // Opaque horizontal slide (a push/pop), so the two screens never overlap-fade and
        // flash both at once the way the default cross-fade does.
        enterTransition = { slideInHorizontally(initialOffsetX = { it }) },
        exitTransition = { slideOutHorizontally(targetOffsetX = { -it / 3 }) },
        popEnterTransition = { slideInHorizontally(initialOffsetX = { -it / 3 }) },
        popExitTransition = { slideOutHorizontally(targetOffsetX = { it }) },
    ) {
        composable(Route.Onboarding.path) {
            OnboardingScreen(
                // Onboarding is a one-time flow, so leaving it drops it off the back stack:
                // a back press from the conversation must not walk into the welcome again.
                onFinished = {
                    navController.navigate(Route.Conversation.path) {
                        popUpTo(Route.Onboarding.path) { inclusive = true }
                    }
                },
                onPair = { navController.navigate(Route.Pairing.path) },
                onEnroll = { navController.navigate(Route.Enrollment.path) },
            )
        }
        conversationDestination(navController, handoff)
        composable(Route.Tools.path) {
            ToolsScreen(onBack = { navController.popBackStack() })
        }
        composable(Route.Settings.path) {
            SettingsScreen(
                onBack = { navController.popBackStack() },
                onPair = { navController.navigate(Route.Pairing.path) },
                onOpenWakeWord = { navController.navigate(Route.WakeWord.path) },
                onOpenDiagnostics = { navController.navigate(Route.Diagnostics.path) },
                // An erase returns the app to a fresh install, including the onboarding flag, so
                // the user lands back on the welcome with nothing behind it on the back stack.
                onErased = {
                    navController.navigate(Route.Onboarding.path) {
                        popUpTo(0) { inclusive = true }
                    }
                },
            )
        }
        composable(Route.Diagnostics.path) {
            DiagnosticsScreen(onBack = { navController.popBackStack() })
        }
        composable(Route.Pairing.path) {
            PairingScreen(
                onBack = { navController.popBackStack() },
                // Pairing is reached from two places. From settings, finishing goes home, past
                // the settings screen it was opened from. From the onboarding step there is no
                // conversation on the back stack yet, so it just returns to the flow, which
                // picks the new pairing up on resume.
                onDone = {
                    if (!navController.popBackStack(Route.Conversation.path, inclusive = false)) {
                        navController.popBackStack()
                    }
                },
            )
        }
        wakeWordDestinations(navController)
        voiceCommandsDestination(navController)
        projectDestination(navController, handoff)
    }
}

/**
 * The conversation, the home screen. Its drawer reaches tools, settings, the Voice commands list
 * and each project's screen; [handoff] carries back what a project screen asked of it.
 */
private fun NavGraphBuilder.conversationDestination(
    navController: NavController,
    handoff: ConversationHandoff,
) {
    composable(Route.Conversation.path) {
        ConversationScreen(
            navigation =
                DrawerNavigation(
                    onOpenTools = { navController.navigate(Route.Tools.path) },
                    onOpenSettings = { navController.navigate(Route.Settings.path) },
                    onOpenVoiceCommands = { navController.navigate(Route.VoiceCommands.path) },
                    onOpenProject = { navController.navigate(Route.projectPath(it)) },
                ),
            handoff = handoff,
        )
    }
}

/**
 * One project's screen, reached from its drawer header. What it does to the conversation
 * (open a chat, start a chat in the project, read the projects again after a change, a project
 * that is gone) is posted to [handoff] as the conversation's own intents; every effect but a
 * project change also returns to the conversation, which applies them as it comes back.
 */
private fun NavGraphBuilder.projectDestination(
    navController: NavController,
    handoff: ConversationHandoff,
) {
    composable(
        Route.Project.path,
        arguments = listOf(navArgument(ProjectViewModel.PROJECT_ID_ARG) { type = NavType.StringType }),
    ) {
        ProjectScreen(
            onBack = { navController.popBackStack() },
            onEffect = { effect ->
                conversationIntents(effect).forEach(handoff::post)
                if (effect.leavesScreen) navController.popBackStack(Route.Conversation.path, inclusive = false)
            },
        )
    }
}

/**
 * The Voice commands list, reached from the drawer's bottom row. Returning to the conversation
 * reloads the drawer's list, so a chat kept, pinned or deleted here is reflected there.
 */
private fun NavGraphBuilder.voiceCommandsDestination(navController: NavController) {
    composable(Route.VoiceCommands.path) {
        VoiceCommandsScreen(onBack = { navController.popBackStack() })
    }
}

/**
 * The wake-word status screen and the enrollment capture it opens (issue #390). Pulled into a
 * [NavGraphBuilder] extension so the host's graph reads as a list of destinations.
 */
private fun NavGraphBuilder.wakeWordDestinations(navController: NavController) {
    composable(Route.WakeWord.path) {
        // The persistent wake-word screen: view the calibration, flip voice match, recalibrate.
        WakeWordStatusScreen(
            onBack = { navController.popBackStack() },
            onRecalibrate = { navController.navigate(Route.Enrollment.path) },
        )
    }
    composable(Route.Enrollment.path) {
        // The capture flow, reached from the status screen (Recalibrate) and from the onboarding
        // wake-word step; both just pop back, and each re-reads the new calibration on resume.
        WakeWordEnrollmentScreen(onBack = { navController.popBackStack() })
    }
}

/** The route a launch opens on: the first-run flow until the user has completed it. */
@Composable
private fun rememberStartDestination(): String {
    val context = LocalContext.current
    return remember(context) {
        if (OnboardingCompletionStore(context).isComplete()) {
            Route.Conversation.path
        } else {
            Route.Onboarding.path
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
