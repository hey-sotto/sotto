// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import androidx.compose.runtime.Composable
import com.doyledit.sotto.chat.ConversationViewModel
import com.doyledit.sotto.voice.OnDeviceDictation
import com.doyledit.sotto.voice.OnDeviceTts

/**
 * The bottom-anchored voice overlay a background "Hey sotto" opens over whatever app is on
 * screen (issue #388). It runs the same [rememberVoiceLoop] the full-screen in-app voice mode
 * runs, drawn compact by [VoiceOverlayContent], and is hosted in the assistant session window
 * (see [com.doyledit.sotto.assist.SottoVoiceInteractionSession]).
 *
 * Unlike the in-app entry there is no microphone-permission gate here: a wake only fires when
 * the wake word is armed, which already requires `RECORD_AUDIO`
 * ([com.doyledit.sotto.voice.WakeWord.isArmed]), so the capture is guaranteed to be permitted.
 *
 * Arguments:
 *     viewModel: The shared conversation engine; a voice turn is an ordinary chat turn.
 *     dictation: The session-owned recognizer (the overlay does not share the Activity's).
 *     tts: The session-owned Kokoro voice.
 *     onExit: Dismiss the overlay (tap-away or Close); the session finishes on this.
 */
@Composable
fun VoiceOverlay(
    viewModel: ConversationViewModel,
    dictation: OnDeviceDictation,
    tts: OnDeviceTts,
    onExit: () -> Unit,
) {
    val loop = rememberVoiceLoop(viewModel, dictation, tts, onExit, overlay = true)
    VoiceOverlayContent(ui = loop.ui, actions = loop.actions, settings = loop.settings)
}
