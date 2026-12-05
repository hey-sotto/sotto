// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto

import android.content.Intent
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.doyledit.sotto.assist.AssistIntents
import com.doyledit.sotto.assist.AssistInvocations
import com.doyledit.sotto.settings.AppPreferencesStore
import com.doyledit.sotto.tools.ToolLoop
import com.doyledit.sotto.ui.SottoNavHost
import com.doyledit.sotto.ui.theme.SottoTheme

/**
 * The single entry-point activity. Hosts the navigation graph: a fresh install opens the
 * first-run flow, and every launch after that opens the conversation, with tools, settings,
 * and pairing reachable from there.
 *
 * It is also where an assist gesture lands (issue #289), whether the system routed it through
 * [com.doyledit.sotto.assist.SottoVoiceInteractionSession] or straight to the activity's
 * `ACTION_ASSIST` filter. Either way the invocation is latched once here, so the conversation
 * screen opens the same way however the user summoned it.
 *
 * `POST_NOTIFICATIONS` is deliberately not requested here. The first-run flow primes and asks
 * for it (issue #298), and Android permanently denies a permission after two dismissals, so a
 * bare re-ask on a later launch would spend the user's remaining chance on a cold dialog they
 * have already answered. A user who declined it keeps the choice: the ongoing link notification
 * and every alert in `notify/` (issue #301) simply stay silent, and the app runs either way.
 */
class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        // The hotword loop: a microphone foreground service may only be
        // started while the app is in the foreground. A no-op unless the user turned the wake
        // word on and granted the microphone (issue #288), and idempotent once running.
        WakeWordService.start(this)
        latchAssistInvocation(intent)
        enableEdgeToEdge()
        setContent {
            SottoApp()
        }
    }

    // The tool-loop link is started from every visible start, not only a cold create: after a
    // foreground-service timeout the process and a stopped activity survive, so tapping the "link
    // paused" notice or returning from recents runs onStart but not onCreate. The start is allowed
    // under the background-start restrictions because the activity is visible (docs/specs/tools.md
    // section 3). A no-op until a Mac is paired, and harmless when the service already runs (it
    // only delivers onStartCommand).
    override fun onStart() {
        super.onStart()
        ToolLoopService.start(this)
        // The Assistant role moves in system settings; re-report if it did while we were away.
        ToolLoop.getInstance(applicationContext).onAppForeground()
    }

    // A gesture on an already-running sotto arrives here (the activity is singleTop), so the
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
}

@Composable
fun SottoApp() {
    // The theme is read from the settings store rather than passed in, so a change on the
    // settings screen repaints the whole app immediately instead of on the next launch.
    val preferences by AppPreferencesStore.forContext(LocalContext.current).state.collectAsStateWithLifecycle()
    SottoTheme(theme = preferences.theme) {
        SottoNavHost(modifier = Modifier.fillMaxSize())
    }
}
