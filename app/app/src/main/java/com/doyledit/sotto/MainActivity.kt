// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import com.doyledit.sotto.assist.AssistIntents
import com.doyledit.sotto.assist.AssistInvocations
import com.doyledit.sotto.ui.SottoNavHost
import com.doyledit.sotto.ui.theme.SottoTheme

/**
 * The single entry-point activity. Hosts the navigation graph: the conversation is
 * home, with settings and pairing reachable from the top bar.
 *
 * It is also where an assist gesture lands (issue #289), whether the system routed it through
 * [com.doyledit.sotto.assist.SottoVoiceInteractionSession] or straight to the activity's
 * `ACTION_ASSIST` filter. Either way the invocation is latched once here, so the conversation
 * screen opens the same way however the user summoned it.
 */
class MainActivity : ComponentActivity() {
    // Result ignored: the tool-loop service runs whether or not notifications are granted;
    // the permission only governs whether the user sees the ongoing link notification.
    private val requestNotificationPermission =
        registerForActivityResult(ActivityResultContracts.RequestPermission()) { }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        maybeRequestNotificationPermission()
        // Start the tool-loop link from this foreground context, so the foreground-service
        // start is allowed under the background-start restrictions (docs/specs/tools.md
        // section 3). A no-op until a Mac is paired, and idempotent once running.
        ToolLoopService.start(this)
        // Same reasoning for the hotword loop: a microphone foreground service may only be
        // started while the app is in the foreground. A no-op unless the user turned the wake
        // word on and granted the microphone (issue #288), and idempotent once running.
        WakeWordService.start(this)
        latchAssistInvocation(intent)
        enableEdgeToEdge()
        setContent {
            SottoApp()
        }
    }

    // A gesture on an already-running Sotto arrives here (the activity is singleTop), so the
    // second "Hey, assistant" is honored rather than swallowed by the live instance.
    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        latchAssistInvocation(intent)
    }

    /**
     * Turn an incoming assist intent into a pending [AssistInvocations] entry for the
     * conversation screen, then strip the action off the activity's intent so a relaunch that
     * reuses it (a configuration change) does not read as a second gesture. The system keeps its
     * own copy of the launch intent, which this cannot touch, so a task resumed from recents
     * after a process death still replays the assist; the latch's freshness window is what drops
     * that one rather than arming the microphone long after the user spoke.
     */
    private fun latchAssistInvocation(intent: Intent?) {
        val keyboard = intent?.getBooleanExtra(Intent.EXTRA_ASSIST_INPUT_HINT_KEYBOARD, false) == true
        val mode = AssistIntents.modeFor(intent?.action, keyboard) ?: return
        AssistInvocations.shared.signal(mode)
        intent?.action = null
    }

    // Android 13+ gates posting a notification behind a runtime permission; ask once so the
    // ongoing tool-link notification is visible. Pre-13 the permission does not exist.
    private fun maybeRequestNotificationPermission() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) return
        if (checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED) return
        requestNotificationPermission.launch(Manifest.permission.POST_NOTIFICATIONS)
    }
}

@Composable
fun SottoApp() {
    SottoTheme {
        SottoNavHost(modifier = Modifier.fillMaxSize())
    }
}
