// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import android.app.KeyguardManager
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.platform.LocalContext
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import com.doyledit.sotto.tools.ToolLoop
import com.doyledit.sotto.voice.OnDeviceDictation
import com.doyledit.sotto.voice.OnDeviceTts
import com.doyledit.sotto.voice.ScreenOffInterrupts
import com.doyledit.sotto.voice.VoiceConfirmationSession
import com.doyledit.sotto.voice.VoicePreferencesStore
import com.doyledit.sotto.voice.VoiceSurfaceGate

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
 * confirmation controller while the surface is on screen, unmuted, and the phone unlocked, and
 * closed when it leaves. Each request is gated again by [VoiceSurfaceGate]: it is asked out loud
 * only for this surface's own spoken turn ([voiceTurnInFlight]) and only while the surface may
 * still ask, so a typed turn, a backgrounded app, or a locked phone gets the card and its alert.
 * Muting, leaving the screen, or the screen going off mid-question hands the question to the
 * card, so the surface never shows "Microphone muted" over a live mic.
 *
 * Note the turn binding: [VoiceSurfaceGate.recordVoiceTurn] is never called yet, because the phone
 * cannot learn the Mac's turn id for its own send, so today every request goes to the card.
 *
 * Arguments:
 *     dictation: The surface's recognizer.
 *     tts: The surface's voice.
 *     prefsStore: The owner's voice and pace.
 *     muted: Whether the owner muted the surface's mic.
 *     voiceTurnInFlight: Whether a turn this surface sent by voice is still running.
 */
@Composable
internal fun rememberSpokenConfirmation(
    dictation: OnDeviceDictation,
    tts: OnDeviceTts,
    prefsStore: VoicePreferencesStore,
    muted: Boolean,
    voiceTurnInFlight: Boolean,
): VoiceConfirmationSession {
    val context = LocalContext.current
    val controller = remember(context) { ToolLoop.getInstance(context).confirmation }
    val gate =
        remember(context) {
            val keyguard = context.getSystemService(KeyguardManager::class.java)
            // No keyguard service to ask is treated as locked: the card is the safe side.
            VoiceSurfaceGate(isDeviceLocked = { keyguard?.isDeviceLocked ?: true })
        }
    // The in-app activity's lifecycle, or the overlay session host's (resumed only while shown).
    val lifecycleState by LocalLifecycleOwner.current.lifecycle.currentStateFlow.collectAsState()
    val visible = lifecycleState.isAtLeast(Lifecycle.State.STARTED)
    SideEffect {
        gate.voiceTurnInFlight = voiceTurnInFlight
        gate.visible = visible
        gate.muted = muted
    }
    val session =
        remember(dictation, tts, gate) {
            VoiceConfirmationSession.onDevice(
                tts = tts,
                dictation = dictation,
                speakerId = { prefsStore.state.value.speakerId },
                speed = { prefsStore.state.value.speed },
                mayAsk = { request -> gate.allowsSpokenConfirmation(request.turnId) },
                interrupts = ScreenOffInterrupts(context),
            )
        }
    // Declared first so it is disposed last: the session is unregistered before it is closed, so
    // no request can reach a closed session and be denied for it in between.
    DisposableEffect(session) { onDispose { session.close() } }
    DisposableEffect(controller, session, muted, visible) {
        if (!muted && visible && !gate.isDeviceLocked()) {
            controller.registerVoice(session)
        } else {
            // Muted or off screen mid-question: stop the voice and the mic, and use the card.
            session.withdraw()
        }
        onDispose { controller.unregisterVoice(session) }
    }
    return session
}

/** Markdown that can trail a reply's closing question mark. */
private const val TRAILING_MARKUP = "*_`\"')"
