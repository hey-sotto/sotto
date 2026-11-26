// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import android.app.Activity
import android.app.KeyguardManager
import android.content.Context
import android.content.ContextWrapper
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
import com.doyledit.sotto.voice.DictationEngine
import com.doyledit.sotto.voice.OnDeviceTts
import com.doyledit.sotto.voice.ScreenOffInterrupts
import com.doyledit.sotto.voice.VoiceConfirmationSession
import com.doyledit.sotto.voice.VoicePreferencesStore
import com.doyledit.sotto.voice.VoiceSurfaceGate
import com.doyledit.sotto.voice.VoiceTurnTracker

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
 * The spoken-confirmation half of one voice surface: [session], registered with the tool loop's
 * confirmation controller while the surface is open, and [turns], the handle its send path uses
 * to mint, record, and drop the id of each spoken turn.
 *
 * Arguments:
 *     session: The surface's confirmer.
 *     turns: The surface's spoken-turn tracker; [VoiceTurnTracker.begin] before each voice send,
 *         [VoiceTurnTracker.end] when that turn ends.
 */
internal class SpokenConfirmationSurface(
    val session: VoiceConfirmationSession,
    val turns: VoiceTurnTracker,
)

/**
 * End [this] session as its surface goes away. A configuration change recreates the activity, so
 * the question in flight is withdrawn to the confirmation card, where Approve or Deny resolves the
 * still-pending request once; a spoken answer in the teardown can no longer approve it. Any other
 * exit (back, leaving voice mode, the process ending) closes the session, which denies it.
 *
 * Arguments:
 *     changingConfigurations: Whether the surface is going away only to be rebuilt.
 */
internal fun VoiceConfirmationSession.endSurface(changingConfigurations: Boolean) {
    if (changingConfigurations) withdraw() else close()
}

private tailrec fun Context.findActivity(): Activity? =
    when (this) {
        is Activity -> this
        is ContextWrapper -> baseContext.findActivity()
        else -> null
    }

/**
 * The spoken-confirmation session for this voice surface, registered with the tool loop's
 * confirmation controller while the surface is on screen, unmuted, and the phone unlocked, and
 * closed when it leaves. Each request is gated again by [VoiceSurfaceGate]: it is asked out loud
 * only when its `turn_id` is one this surface minted for a spoken send that is still running
 * (sent as `X-Sotto-Turn-Id`, which the Mac stamps on that turn's `tool.invoke` frames), and only
 * while the surface may still ask, so a typed turn, another surface's turn, a backgrounded app,
 * or a locked phone gets the card and its alert. Muting, leaving the screen, or the screen going
 * off mid-question hands the question to the card, so the surface never shows "Microphone muted"
 * over a live mic. Leaving the surface ends its current turn.
 *
 * Arguments:
 *     dictation: The surface's recognizer.
 *     tts: The surface's voice.
 *     prefsStore: The owner's voice and pace.
 *     muted: Whether the owner muted the surface's mic.
 *     owns: Whether the surface owns the shared dictation engine. A surface that does not is not
 *         registered and never asks out loud, so its requests go to the card or to the owner.
 */
@Composable
internal fun rememberSpokenConfirmation(
    dictation: DictationEngine,
    tts: OnDeviceTts,
    prefsStore: VoicePreferencesStore,
    muted: Boolean,
    owns: Boolean,
): SpokenConfirmationSurface {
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
        gate.visible = visible && owns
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
    // Only the record/forget handle reaches the send path, not the gate.
    val turns = remember(gate) { VoiceTurnTracker(gate) }
    // Declared first so it is disposed last: the session is unregistered before it is closed, so
    // no request can reach a closed session and be denied for it in between. The surface going
    // away also ends its spoken turn.
    val activity = remember(context) { context.findActivity() }
    DisposableEffect(session) {
        onDispose {
            turns.end()
            // A rotation, dark mode, font scale or locale change recreates the activity: the
            // question goes to the card rather than being denied. Any other exit denies.
            session.endSurface(changingConfigurations = activity?.isChangingConfigurations == true)
        }
    }
    DisposableEffect(controller, session, muted, visible, owns) {
        val mayRegister = !muted && visible && owns
        if (mayRegister && !gate.isDeviceLocked()) {
            controller.registerVoice(session)
        } else {
            // Muted or off screen mid-question: stop the voice and the mic, and use the card.
            session.withdraw()
        }
        onDispose { controller.unregisterVoice(session) }
    }
    return remember(session, turns) { SpokenConfirmationSurface(session, turns) }
}

/** Markdown that can trail a reply's closing question mark. */
private const val TRAILING_MARKUP = "*_`\"')"
