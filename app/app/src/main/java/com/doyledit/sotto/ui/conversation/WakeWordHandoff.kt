// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.snapshotFlow
import androidx.compose.ui.platform.LocalContext
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.doyledit.sotto.voice.AppMicInputs
import com.doyledit.sotto.voice.OnDeviceDictation
import com.doyledit.sotto.voice.WakeWord
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.distinctUntilChanged

/**
 * Bridges the always-listening hotword loop to the conversation screen (issue #288). Two
 * directions, both effects only (it renders nothing):
 *
 * - The microphone is exclusive, so the loop stands down while voice mode or composer
 *   dictation is capturing and picks it back up once they let go, including when the screen
 *   leaves the composition mid-turn. The handoff is reactive (it follows the dictation state
 *   rather than gating the start of capture), so the two can briefly overlap at the instant
 *   dictation opens; the loop releases the recorder within one frame. Voice mode's hands-free
 *   reopen is the exception: it awaits the listener's recorder first (`AppMicPolicy`). While the
 *   app is off screen, in-app voice mode's capture is gone, so the listener gets the mic back
 *   once that recorder is closed (only when the wake word is armed).
 * - A spotted "Hey Sotto" waits in the wake latch until a composition claims it, which is what
 *   makes a wake survive the app not being on screen when it fired. Exactly one claim wins, so
 *   a recomposition cannot open voice mode twice off one phrase, and a wake that waited past
 *   its freshness window is dropped rather than arming the microphone out of the blue.
 *
 * Arguments:
 *     dictation: The shared dictation engine, watched for when the composer holds the mic.
 *     voiceModeActive: Whether the full-screen voice loop currently holds the mic.
 *     onWake: Enters voice mode; called once per spotted phrase.
 */
@Composable
internal fun WakeWordHandoff(
    dictation: OnDeviceDictation,
    voiceModeActive: Boolean,
    onWake: () -> Unit,
) {
    val context = LocalContext.current
    val wakeWord = remember(context) { WakeWord.getInstance(context) }
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    // Driven by lifecycle events, not recomposition: the window recomposer pauses at ON_STOP, so a
    // recomposition would never report that the app left the screen.
    val onScreen = remember(lifecycle) { MutableStateFlow(lifecycle.currentState.isAtLeast(Lifecycle.State.STARTED)) }
    DisposableEffect(lifecycle) {
        val observer =
            LifecycleEventObserver { _, event ->
                when (event) {
                    Lifecycle.Event.ON_START -> onScreen.value = true
                    Lifecycle.Event.ON_STOP -> onScreen.value = false
                    else -> Unit
                }
            }
        lifecycle.addObserver(observer)
        onDispose { lifecycle.removeObserver(observer) }
    }
    val voiceMode by rememberUpdatedState(voiceModeActive)
    // The assistant voice overlay (issue #388) holds the mic from a session window outside this
    // activity and pauses the listener itself; while it does, this activity must not resume the
    // loop back onto the mic the overlay is using. While the app is away, voice mode's capture is
    // gone and the wake listener gets the mic back (AppMicPolicy), awaiting the voice recorder.
    LaunchedEffect(wakeWord, dictation, onScreen) {
        combine(
            snapshotFlow { voiceMode },
            dictation.state,
            wakeWord.overlayActive,
            onScreen,
        ) { voice, state, overlay, visible -> AppMicInputs(voice, state.isListening, overlay, visible) }
            .distinctUntilChanged()
            .collectLatest { inputs -> wakeWord.appMic.settle(inputs, dictation::awaitReleased) }
    }
    DisposableEffect(wakeWord) {
        onDispose { if (!wakeWord.overlayActive.value) wakeWord.listener.resume() }
    }
    val pendingWake by wakeWord.events.pending.collectAsStateWithLifecycle()
    LaunchedEffect(pendingWake) {
        if (pendingWake != null && wakeWord.events.consume()) onWake()
    }
}
