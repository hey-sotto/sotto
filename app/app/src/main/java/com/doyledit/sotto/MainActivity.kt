// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Scaffold
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import com.doyledit.sotto.ui.conversation.ConversationScreen
import com.doyledit.sotto.ui.theme.SottoTheme

/**
 * The single entry-point activity. Hosts the conversation screen, which now carries a
 * project selector above the transcript; settings and the voice overlay arrive in the
 * following Phase 2 and Phase 3 issues.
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
        Scaffold(modifier = Modifier.fillMaxSize()) { innerPadding ->
            ConversationScreen(modifier = Modifier.padding(innerPadding))
        }
    }
}
