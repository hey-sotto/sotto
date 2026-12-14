// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/**
 * A guard against the gear crash: the assistant session's window context is type 2031 and a
 * Compose `Dialog` (a `ModalBottomSheet`, `AlertDialog`, `DropdownMenu` or `Popup`) opens a type 2
 * window, which Android refuses with "Window type mismatch". The session UI must draw everything
 * inside its own window.
 */
class VoiceOverlayNoDialogTest {
    private val base = "src/main/java/com/doyledit/sotto"
    private val dialogTokens =
        listOf(
            "ModalBottomSheet",
            "AlertDialog",
            "Dialog(",
            "DropdownMenu",
            "Popup(",
            "DatePicker",
            "TimePicker",
            "BottomSheetScaffold",
        )

    private fun text(path: String) = File("$base/$path").readText()

    private fun dialogsIn(source: String) =
        source
            .lines()
            .filterNot { it.trimStart().startsWith("import ") || it.trimStart().startsWith("//") }
            .filterNot { it.trimStart().startsWith("*") || it.trimStart().startsWith("/*") }
            .filter { line -> dialogTokens.any { it in line } }

    @Test
    fun theFilesOnlyTheSessionDrawsHoldNoDialog() {
        val files =
            listOf("ui/conversation/VoiceOverlay.kt", "ui/conversation/VoiceSettingsSheet.kt") +
                File("$base/assist").listFiles { f -> f.extension == "kt" }!!.map { "assist/${it.name}" }
        for (path in files) assertEquals("$path draws a dialog", emptyList<String>(), dialogsIn(text(path)))
    }

    @Test
    fun theSharedLoopOpensItsSheetOnlyOutsideTheOverlay() {
        val source = text("ui/conversation/VoiceModeScreen.kt")
        val sheets = source.lines().filter { it.trim() == "ModalBottomSheet(" }
        assertEquals(sheets.toString(), 1, sheets.size)
        assertTrue(source.contains("if (showSettings && !overlay) {\n        ModalBottomSheet("))
    }
}
