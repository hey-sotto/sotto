// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.platform.LocalContext
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import com.doyledit.sotto.voice.DictationEngine
import com.doyledit.sotto.voice.DictationOwnership
import com.doyledit.sotto.voice.OwnedDictation
import com.doyledit.sotto.voice.VoiceEngines

/**
 * This voice surface's view of the shared dictation engine (issue #440). The surface is "shown"
 * while its lifecycle is at least STARTED (the activity's, or the overlay session host's, which is
 * resumed only while the overlay is up); the most recently shown surface owns the engine. A surface
 * that does not own it sees a blank state and cannot start, stop or cancel it, so it never consumes
 * the owner's finals, opens its mic, or registers as the confirmation voice.
 *
 * Arguments:
 *     engine: The shared recognizer, which must be [VoiceEngines.dictation].
 *     enabled: Whether the surface is in use at all. The composer is shown only while voice mode is
 *         not up, so it never competes with the loop that covers it.
 */
@Composable
internal fun rememberOwnedDictation(
    engine: DictationEngine,
    enabled: Boolean = true,
): OwnedDictation {
    val context = LocalContext.current
    val ownership = remember(context) { VoiceEngines.ownership(context) }
    val surface = remember { Any() }
    val scope = rememberCoroutineScope()
    val owned = remember(engine, ownership, surface, scope) { OwnedDictation(engine, ownership, surface, scope) }
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    // True when a configuration change (or a restore) rebuilt this surface: the saved flag was set
    // by an earlier instance. Only its first bind is quiet; a later toggle of [enabled] is the
    // owner's own act and takes the engine as usual.
    val saved = rememberSaveable { mutableStateOf(false) }
    val recreated = remember { booleanArrayOf(saved.value) }
    SideEffect { saved.value = true }
    DisposableEffect(ownership, surface, lifecycle, enabled) {
        val unbind = lifecycle.bindDictationOwnership(ownership, surface, enabled, recreated[0])
        recreated[0] = false
        onDispose(unbind)
    }
    return owned
}

/**
 * Make [surface] a member of [ownership]'s stack while [lifecycle] is at least STARTED (and
 * [enabled]), following the lifecycle events themselves rather than a recomposition. The overlay's
 * window recomposer pauses at ON_STOP, so a recomposition-driven release never ran while the
 * session was hidden but kept warm.
 *
 * Arguments:
 *     ownership: The engine's arbiter.
 *     surface: The surface's identity token.
 *     enabled: Whether the surface is in use at all; a disabled one is never shown.
 *     recreated: Whether a configuration change rebuilt the surface. Its first show then joins
 *         below any surface already shown (an overlay) instead of on top, so it cannot cancel the overlay's
 *         capture or spoken question (issue #441).
 *
 * Returns:
 *     A function that stops following the lifecycle and removes the surface from the stack.
 */
internal fun Lifecycle.bindDictationOwnership(
    ownership: DictationOwnership,
    surface: Any,
    enabled: Boolean,
    recreated: Boolean = false,
): () -> Unit {
    // One-shot: only the first show after the rebuild joins quietly, later starts go on top.
    var quiet = recreated
    val observer =
        LifecycleEventObserver { _, event ->
            when (event) {
                Lifecycle.Event.ON_START ->
                    if (enabled) {
                        ownership.show(surface, onTop = !quiet)
                        quiet = false
                    }
                Lifecycle.Event.ON_STOP, Lifecycle.Event.ON_DESTROY -> ownership.hide(surface)
                else -> Unit
            }
        }
    addObserver(observer)
    return {
        removeObserver(observer)
        ownership.hide(surface)
    }
}

/**
 * Voice mode as it comes back from saved state: kept only while the microphone is still granted,
 * since a restore does not pass the permission gate a fresh entry does (a revoked grant kills the
 * process, and the restored screen would open a mic the OS refuses).
 *
 * Arguments:
 *     restored: The saved value.
 *     micGranted: Whether `RECORD_AUDIO` is granted now.
 */
internal fun restoredVoiceMode(
    restored: Boolean,
    micGranted: Boolean,
): Boolean = restored && micGranted
