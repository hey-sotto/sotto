// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.put
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Unit tests for [ClipboardToolExecutor] (docs/specs/tools.md section 6, `read_clipboard` and
 * `write_clipboard`). They drive the executor against a fake [Clipboard] seam, covering the
 * read of text and of an empty clipboard, the write of validated text, a missing write body,
 * and an unsupported tool `name`.
 */
class ClipboardToolExecutorTest {
    private class FakeClipboard(var contents: String? = null) : Clipboard {
        override fun read(): String? = contents

        override fun write(text: String) {
            contents = text
        }
    }

    @Test
    fun readReturnsTextAndNotEmpty() =
        runBlocking {
            val executor = ClipboardToolExecutor(FakeClipboard("hello"))
            val output = (executor.execute("read_clipboard", buildJsonObject { }) as ToolOutcome.Ok).output.jsonObject

            assertEquals("hello", (output["text"] as JsonPrimitive).contentOrNull)
            assertEquals(false, (output["empty"] as JsonPrimitive).booleanOrNull)
        }

    @Test
    fun readOfEmptyClipboardReportsEmpty() =
        runBlocking {
            val executor = ClipboardToolExecutor(FakeClipboard(null))
            val output = (executor.execute("read_clipboard", buildJsonObject { }) as ToolOutcome.Ok).output.jsonObject

            assertEquals("", (output["text"] as JsonPrimitive).contentOrNull)
            assertEquals(true, (output["empty"] as JsonPrimitive).booleanOrNull)
        }

    @Test
    fun writeCopiesValidatedText() =
        runBlocking {
            val clipboard = FakeClipboard()
            val outcome =
                ClipboardToolExecutor(clipboard).execute("write_clipboard", buildJsonObject { put("text", "copied") })

            assertTrue(outcome is ToolOutcome.Ok)
            assertEquals("copied", clipboard.contents)
        }

    @Test
    fun writeWithoutTextIsBadArguments() =
        runBlocking {
            val clipboard = FakeClipboard()
            val outcome =
                ClipboardToolExecutor(clipboard).execute("write_clipboard", buildJsonObject { put("text", JsonNull) })

            assertEquals("bad_arguments", (outcome as ToolOutcome.Failed).code)
            assertEquals("the clipboard is untouched on bad arguments", null, clipboard.contents)
        }

    @Test
    fun unsupportedToolIsFailed() =
        runBlocking {
            val outcome = ClipboardToolExecutor(FakeClipboard()).execute("send_sms", buildJsonObject { })

            assertEquals("unsupported_tool", (outcome as ToolOutcome.Failed).code)
        }
}
