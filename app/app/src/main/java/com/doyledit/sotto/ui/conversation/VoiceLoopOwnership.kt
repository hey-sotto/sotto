// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.ui.platform.LocalContext
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import com.doyledit.sotto.voice.DictationEngine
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
    val lifecycleState by LocalLifecycleOwner.current.lifecycle.currentStateFlow.collectAsState()
    val shown = enabled && lifecycleState.isAtLeast(Lifecycle.State.STARTED)
    DisposableEffect(ownership, surface, shown) {
        if (shown) ownership.show(surface)
        onDispose { ownership.hide(surface) }
    }
    return owned
}
