// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import com.doyledit.sotto.ui.SottoNavHost
import com.doyledit.sotto.ui.theme.SottoTheme

/**
 * The single entry-point activity. Hosts the navigation graph: the conversation is
 * home, with settings and pairing reachable from the top bar.
 */
class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        setContent {
            SottoApp()
        }
    }
}

@Composable
fun SottoApp() {
    SottoTheme {
        SottoNavHost(modifier = Modifier.fillMaxSize())
    }
}
