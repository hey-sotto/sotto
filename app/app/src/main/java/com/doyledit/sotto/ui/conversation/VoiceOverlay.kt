// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.platform.LocalContext
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.repeatOnLifecycle
import com.doyledit.sotto.chat.ConversationViewModel
import com.doyledit.sotto.tools.ContactsAccessRequests
import com.doyledit.sotto.tools.ToolLoop
import com.doyledit.sotto.ui.tools.BlockedGrantStore
import com.doyledit.sotto.voice.OnDeviceDictation
import com.doyledit.sotto.voice.OnDeviceTts
import kotlinx.coroutines.launch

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
 *     launchers: Starts the translucent permission screen and the settings page through the
 *         session, since the session window cannot ask the system itself.
 */
@Composable
fun VoiceOverlay(
    viewModel: ConversationViewModel,
    dictation: OnDeviceDictation,
    tts: OnDeviceTts,
    onExit: () -> Unit,
    launchers: PopupLaunchers = PopupLaunchers(),
) {
    val loop = rememberVoiceLoop(viewModel, dictation, tts, onExit, overlay = true)
    // The popup draws the confirmation itself: a session window cannot show a dialog, and the
    // conversation screen that normally hosts the card is not on screen. The question asked aloud
    // is drawn too, so a tap answers it as well as a spoken yes or no.
    val context = LocalContext.current
    val controller = remember(context) { ToolLoop.getInstance(context).confirmation }
    val confirmation by controller.state.collectAsStateWithLifecycle()
    // A name lookup that needed contacts raises a request; the popup asks through the permission
    // screen, then shows the same banner the conversation screen does (Allow, or Open settings).
    val contacts =
        remember(context) {
            ContactsAccessPromptState(
                PopupContactsAccessDevice(context, launchers.appSettings),
                BlockedGrantStore.forContext(context.applicationContext),
            )
        }
    contacts.launch = launchers.contactsPrompt
    LaunchedEffect(contacts) { if (ContactsAccessRequests.takeReturned()) contacts.onReturned() }
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    LaunchedEffect(contacts, lifecycle) {
        lifecycle.repeatOnLifecycle(Lifecycle.State.STARTED) {
            launch { ContactsAccessRequests.requests.collect { contacts.onNeeded() } }
        }
    }
    VoiceOverlayContent(
        ui = loop.ui,
        actions = loop.actions,
        settings = loop.settings,
        notices = PopupNotices(confirmation.pending ?: confirmation.asking, controller::onIntent, contacts),
    )
}
