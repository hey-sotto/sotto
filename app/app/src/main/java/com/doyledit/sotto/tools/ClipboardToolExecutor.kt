// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import com.doyledit.sotto.tools.ToolArguments.string
import kotlinx.coroutines.CancellationException
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

/**
 * Reads and writes the system clipboard (docs/specs/tools.md section 6, `read_clipboard` and
 * `write_clipboard`). The on-device implementation wraps [ClipboardManager]; unit tests supply
 * a fake so the executor's parsing and mapping run without a device. Neither operation needs a
 * runtime permission; `read_clipboard` is medium-risk and gated by the handler's policy instead.
 */
interface Clipboard {
    /** The current clipboard text, or null when the clipboard is empty or holds no text. */
    fun read(): String?

    /** Replace the clipboard contents with [text]. */
    fun write(text: String)
}

/**
 * The on-device executor for `read_clipboard` and `write_clipboard` (docs/specs/tools.md section
 * 6). It routes on the tool `name`: a read returns the current text (or an `empty` flag), a
 * write copies validated `{text}` onto the clipboard. It reports [ToolOutcome.Ok] on success and
 * [ToolOutcome.Failed] on a malformed argument, an unsupported tool, or a clipboard error.
 *
 * Arguments:
 *     clipboard: The clipboard seam.
 */
class ClipboardToolExecutor(private val clipboard: Clipboard) : DeviceToolExecutor {
    override suspend fun execute(
        tool: String,
        arguments: JsonElement,
    ): ToolOutcome =
        when (tool) {
            "read_clipboard" -> read()
            "write_clipboard" -> write(arguments)
            else -> ToolOutcome.Failed("unsupported_tool", "clipboard executor does not run '$tool'")
        }

    private fun read(): ToolOutcome =
        runCatching {
            val text = clipboard.read()
            ToolOutcome.Ok(
                buildJsonObject {
                    put("text", text.orEmpty())
                    put("empty", text.isNullOrEmpty())
                },
            )
        }.getOrElse(::mapFailure)

    private fun write(arguments: JsonElement): ToolOutcome {
        val text =
            ToolArguments.asObject(arguments)?.string("text")
                ?: return ToolOutcome.Failed("bad_arguments", "expected an object with 'text'")
        return runCatching {
            clipboard.write(text)
            ToolOutcome.Ok(buildJsonObject { put("written", true) })
        }.getOrElse(::mapFailure)
    }

    private fun mapFailure(failure: Throwable): ToolOutcome {
        if (failure is CancellationException || failure !is Exception) throw failure
        return ToolOutcome.Failed("clipboard_failed", failure.message ?: "The clipboard could not be accessed.")
    }

    companion object {
        /**
         * Build the production executor from a [context], wrapping the platform clipboard.
         * Registered under `read_clipboard` and `write_clipboard` in the tool-loop graph.
         *
         * Arguments:
         *     context: Any context; the application context is used.
         */
        fun fromContext(context: Context): ClipboardToolExecutor {
            return ClipboardToolExecutor(PlatformClipboard(context.applicationContext))
        }
    }
}

/**
 * The on-device [Clipboard] over [ClipboardManager]. Not unit-tested (it needs a real device);
 * the executor's logic is tested through the fake seam.
 */
private class PlatformClipboard(private val context: Context) : Clipboard {
    private val manager = context.getSystemService(ClipboardManager::class.java)

    override fun read(): String? {
        val clip = manager?.primaryClip
        return if (clip == null || clip.itemCount == 0) {
            null
        } else {
            clip.getItemAt(0).coerceToText(context).toString().takeIf(String::isNotEmpty)
        }
    }

    override fun write(text: String) {
        // A null service is a genuine failure, not a silent no-op that would report a false Ok.
        val clipboard = manager ?: error("no clipboard service")
        clipboard.setPrimaryClip(ClipData.newPlainText("SOTTO", text))
    }
}
