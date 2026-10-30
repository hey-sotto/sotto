// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.remember
import androidx.compose.ui.platform.LocalContext
import com.doyledit.sotto.tools.ToolLoop
import com.doyledit.sotto.voice.OnDeviceDictation
import com.doyledit.sotto.voice.OnDeviceTts
import com.doyledit.sotto.voice.VoiceConfirmationSession
import com.doyledit.sotto.voice.VoicePreferencesStore

/**
 * What follows a spoken reply: hands-free always listens again, and push-to-talk listens again
 * only when the reply ends in a question, so it can be answered without a tap. Trailing
 * whitespace and markdown emphasis do not hide the question mark.
 *
 * Arguments:
 *     reply: The reply that just finished playing.
 *     handsFree: Whether the loop is in hands-free mode.
 */
internal fun phaseAfterReply(
    reply: String,
    handsFree: Boolean,
): VoicePhase =
    when {
        handsFree -> VoicePhase.Listening
        reply.trimEnd { it.isWhitespace() || it in TRAILING_MARKUP }.endsWith('?') -> VoicePhase.Listening
        else -> VoicePhase.Idle
    }

/**
 * The spoken-confirmation session for this voice surface, registered with the tool loop's
 * confirmation controller while the surface is open and not muted, and closed when it leaves.
 */
@Composable
internal fun rememberSpokenConfirmation(
    dictation: OnDeviceDictation,
    tts: OnDeviceTts,
    prefsStore: VoicePreferencesStore,
    muted: Boolean,
): VoiceConfirmationSession {
    val context = LocalContext.current
    val controller = remember(context) { ToolLoop.getInstance(context).confirmation }
    val session =
        remember(dictation, tts) {
            VoiceConfirmationSession.onDevice(
                tts = tts,
                dictation = dictation,
                speakerId = { prefsStore.state.value.speakerId },
                speed = { prefsStore.state.value.speed },
            )
        }
    // Declared first so it is disposed last: the session is unregistered before it is closed, so
    // no request can reach a closed session and be denied for it in between.
    DisposableEffect(session) { onDispose { session.close() } }
    // Muted means the owner closed the mic, so a confirmation goes to the card instead.
    DisposableEffect(controller, session, muted) {
        if (!muted) controller.registerVoice(session)
        onDispose { controller.unregisterVoice(session) }
    }
    return session
}

/** Markdown that can trail a reply's closing question mark. */
private const val TRAILING_MARKUP = "*_`\"')"
