// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import android.content.Context
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.gestures.calculateZoom
import androidx.compose.runtime.Composable
import androidx.compose.runtime.compositionLocalOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.input.pointer.PointerInputChange
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalContext

/** The message text scale set by pinch-to-zoom, read by the message and thinking text. */
val LocalChatTextScale = compositionLocalOf { 1f }

const val MIN_TEXT_SCALE = 0.7f
const val MAX_TEXT_SCALE = 2.4f

/** The current text scale and the pinch handler that grows or shrinks it. */
class ChatTextZoom(
    val scale: Float,
    val onZoom: (Float) -> Unit,
)

/** Remember the persisted pinch-to-zoom text scale and a handler that clamps and saves it. */
@Composable
fun rememberChatTextZoom(): ChatTextZoom {
    val context = LocalContext.current
    val store = remember { TextScaleStore(context.applicationContext) }
    var scale by remember { mutableStateOf(store.load()) }
    return ChatTextZoom(scale) { zoom ->
        val next = (scale * zoom).coerceIn(MIN_TEXT_SCALE, MAX_TEXT_SCALE)
        if (next != scale) {
            scale = next
            store.save(next)
        }
    }
}

/** Persists the conversation's pinch-to-zoom text scale across launches, like other chat apps. */
class TextScaleStore(context: Context) {
    private val prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    fun load(): Float = prefs.getFloat(KEY, 1f).coerceIn(MIN_TEXT_SCALE, MAX_TEXT_SCALE)

    fun save(scale: Float) {
        prefs.edit().putFloat(KEY, scale).apply()
    }

    private companion object {
        const val PREFS = "chat_prefs"
        const val KEY = "text_scale"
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
