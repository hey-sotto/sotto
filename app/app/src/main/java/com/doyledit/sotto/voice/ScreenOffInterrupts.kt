// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import androidx.core.content.ContextCompat

/**
 * Stops a live spoken confirmation the moment the screen goes off ([Intent.ACTION_SCREEN_OFF]),
 * which is also the moment a phone locks on its power button or its timeout. Android sends no
 * broadcast for the keyguard engaging by itself, so the session's own lock check (before the mic
 * opens and again before a yes counts) covers the rest. The receiver is registered only while a
 * question is live and unregistered when it ends.
 *
 * Arguments:
 *     context: Any context; the application context is used.
 */
class ScreenOffInterrupts(
    context: Context,
) : QuestionInterrupts {
    private val app = context.applicationContext

    override fun watch(onInterrupt: () -> Unit): AutoCloseable {
        val receiver =
            object : BroadcastReceiver() {
                override fun onReceive(
                    context: Context,
                    intent: Intent,
                ) {
                    if (intent.action == Intent.ACTION_SCREEN_OFF) onInterrupt()
                }
            }
        ContextCompat.registerReceiver(
            app,
            receiver,
            IntentFilter(Intent.ACTION_SCREEN_OFF),
            ContextCompat.RECEIVER_NOT_EXPORTED,
        )
        return AutoCloseable { runCatching { app.unregisterReceiver(receiver) } }
    }
}
