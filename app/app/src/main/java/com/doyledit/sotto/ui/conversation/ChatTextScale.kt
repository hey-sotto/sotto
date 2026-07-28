// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.gestures.calculateZoom
import androidx.compose.runtime.Composable
import androidx.compose.runtime.compositionLocalOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.input.pointer.PointerInputChange
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalContext
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.doyledit.sotto.settings.AppPreferencesStore

/** The message text scale set by pinch-to-zoom, read by the message and thinking text. */
val LocalChatTextScale = compositionLocalOf { 1f }

/** The current text scale and the pinch handler that grows or shrinks it. */
class ChatTextZoom(
    val scale: Float,
    val onZoom: (Float) -> Unit,
)

/**
 * Remember the persisted text scale and a handler that clamps and saves it.
 *
 * The scale is one value with two ways in: this pinch gesture, and the text-size chips in
 * settings. Both read and write [AppPreferencesStore], so a size chosen in settings shows up in
 * the transcript and a pinch shows up as the nearest chip.
 */
@Composable
fun rememberChatTextZoom(): ChatTextZoom {
    val context = LocalContext.current
    val store = remember(context) { AppPreferencesStore.forContext(context) }
    val scale by store.state.collectAsStateWithLifecycle()
    return ChatTextZoom(scale.textScale) { zoom ->
        // The base comes from the flow, not the composed snapshot: Android delivers several
        // pointer events per frame and the collected State cannot update until the dispatch
        // finishes, so compounding off it would drop every delta but the last.
        store.setTextScale(store.state.value.textScale * zoom)
    }
}

/**
 * Report the relative zoom of a two-finger pinch, without touching single-finger gestures so
 * the transcript still scrolls normally. Only multi-touch pinches are consumed.
 */
fun Modifier.pinchTextZoom(onZoom: (Float) -> Unit): Modifier =
    pointerInput(Unit) {
        awaitEachGesture {
            awaitFirstDown(requireUnconsumed = false)
            var event = awaitPointerEvent()
            while (event.changes.any { it.pressed }) {
                val zoom = event.calculateZoom()
                if (event.changes.size >= 2 && zoom != 1f) {
                    onZoom(zoom)
                    event.changes.forEach(PointerInputChange::consume)
                }
                event = awaitPointerEvent()
            }
        }
    }
