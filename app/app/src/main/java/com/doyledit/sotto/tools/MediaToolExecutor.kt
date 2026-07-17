// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import android.content.Context
import android.media.AudioManager
import android.view.KeyEvent
import com.doyledit.sotto.tools.ToolArguments.string
import kotlinx.coroutines.CancellationException
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

/** The playback actions `media_control` accepts (docs/specs/tools.md section 6). */
enum class MediaAction(val wire: String) {
    PLAY("play"),
    PAUSE("pause"),
    NEXT("next"),
    PREVIOUS("previous"),
    STOP("stop"),
    ;

    companion object {
        /** The action for a wire value, or null when it is not one of the enum values. */
        fun fromWire(value: String): MediaAction? = entries.firstOrNull { it.wire == value }
    }
}

/**
 * Sends a media transport command to the active playback session (docs/specs/tools.md section
 * 6, `media_control`). The on-device implementation dispatches media key events through
 * [AudioManager]; unit tests supply a fake so the executor's parsing and mapping run without an
 * audio stack. It needs no runtime permission.
 */
fun interface MediaTransport {
    /** Perform [action] on the active media session. */
    fun dispatch(action: MediaAction)
}

/**
 * The on-device executor for `media_control` (docs/specs/tools.md section 6). It validates the
 * `{action}` enum, dispatches it through [MediaTransport], and reports [ToolOutcome.Ok] on
 * success, or [ToolOutcome.Failed] on a malformed or unknown action or a dispatch error.
 *
 * Arguments:
 *     transport: The media-transport seam.
 */
class MediaToolExecutor(private val transport: MediaTransport) : DeviceToolExecutor {
    override suspend fun execute(
        tool: String,
        arguments: JsonElement,
    ): ToolOutcome {
        val action = ToolArguments.asObject(arguments)?.string("action")?.let(MediaAction::fromWire)
        return if (action == null) {
            ToolOutcome.Failed("bad_arguments", "missing or unknown 'action'")
        } else {
            dispatch(action)
        }
    }

    private fun dispatch(action: MediaAction): ToolOutcome =
        runCatching {
            transport.dispatch(action)
            ToolOutcome.Ok(
                buildJsonObject {
                    put("action", action.wire)
                    put("dispatched", true)
                },
            )
        }.getOrElse { failure ->
            if (failure is CancellationException || failure !is Exception) throw failure
            ToolOutcome.Failed("media_failed", failure.message ?: "The media command could not be sent.")
        }

    companion object {
        /**
         * Build the production executor from a [context], dispatching through [AudioManager].
         * Registered under `media_control` in the tool-loop graph.
         *
         * Arguments:
         *     context: Any context; the application context is used.
         */
        fun fromContext(context: Context): MediaToolExecutor {
            return MediaToolExecutor(AudioManagerTransport(context.applicationContext))
        }
    }
}

/**
 * The on-device [MediaTransport] over [AudioManager.dispatchMediaKeyEvent]. Play and pause map
 * to the dedicated key codes; a key press is a down then up event, matching a real button. Not
 * unit-tested (it needs a real audio stack); the executor's logic is tested through the fake.
 */
private class AudioManagerTransport(context: Context) : MediaTransport {
    private val audio = context.getSystemService(AudioManager::class.java)

    override fun dispatch(action: MediaAction) {
        val keyCode =
            when (action) {
                MediaAction.PLAY -> KeyEvent.KEYCODE_MEDIA_PLAY
                MediaAction.PAUSE -> KeyEvent.KEYCODE_MEDIA_PAUSE
                MediaAction.NEXT -> KeyEvent.KEYCODE_MEDIA_NEXT
                MediaAction.PREVIOUS -> KeyEvent.KEYCODE_MEDIA_PREVIOUS
                MediaAction.STOP -> KeyEvent.KEYCODE_MEDIA_STOP
            }
        // A null service is a genuine failure, not a silent no-op that would report a false Ok;
        // let the executor's runCatching map it to a Failed result.
        val manager = audio ?: error("no audio service")
        manager.dispatchMediaKeyEvent(KeyEvent(KeyEvent.ACTION_DOWN, keyCode))
        manager.dispatchMediaKeyEvent(KeyEvent(KeyEvent.ACTION_UP, keyCode))
    }
}
