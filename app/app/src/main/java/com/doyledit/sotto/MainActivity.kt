// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto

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
import com.doyledit.sotto.settings.AppPreferencesStore
import com.doyledit.sotto.ui.SottoNavHost
import com.doyledit.sotto.ui.theme.SottoTheme

/**
 * The single entry-point activity. Hosts the navigation graph: a fresh install opens the
 * first-run flow, and every launch after that opens the conversation, with tools, settings,
 * and pairing reachable from there.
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
        // Start the tool-loop link from this foreground context, so the foreground-service
        // start is allowed under the background-start restrictions (docs/specs/tools.md
        // section 3). A no-op until a Mac is paired, and idempotent once running.
        ToolLoopService.start(this)
        // Same reasoning for the hotword loop: a microphone foreground service may only be
        // started while the app is in the foreground. A no-op unless the user turned the wake
        // word on and granted the microphone (issue #288), and idempotent once running.
        WakeWordService.start(this)
        enableEdgeToEdge()
        setContent {
            SottoApp()
        }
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
