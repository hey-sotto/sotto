// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.diagnostics

import com.doyledit.sotto.storekey.sweepTempFiles
import com.doyledit.sotto.storekey.writeAtomically
import kotlinx.serialization.json.Json
import java.io.File
import java.io.FileOutputStream
import java.io.RandomAccessFile

/** The JSON-lines reads and writes behind [FileDiagnosticsLog]. Callers hold its file mutex. */
internal object DiagnosticsFileIo {
    private const val TEMP_PREFIX = "diagnostics-"

    private val json =
        Json {
            classDiscriminator = "type"
            encodeDefaults = true
            ignoreUnknownKeys = true
        }

    /** Every parseable event in [file]; a line cut off by a power loss is skipped. */
    fun read(file: File): List<DiagnosticsEvent> {
        if (!file.exists()) return emptyList()
        return file.readLines().mapNotNull { line ->
            if (line.isBlank()) null else runCatching { json.decodeFromString<DiagnosticsEvent>(line) }.getOrNull()
        }
    }

    /** Append [batch] to [file], first ending a line a previous append left cut off. */
    fun append(
        file: File,
        batch: List<DiagnosticsEvent>,
    ) {
        file.parentFile?.mkdirs()
        val prefix = if (endsMidLine(file)) "\n" else ""
        FileOutputStream(file, true).use { out -> out.write((prefix + lines(batch)).toByteArray()) }
    }

    /** Replace [file] with [all], atomically (temp file, fsync, rename). */
    fun rewrite(
        file: File,
        all: List<DiagnosticsEvent>,
    ) {
        writeAtomically(file, TEMP_PREFIX, lines(all).toByteArray())
    }

    /** Delete the staged copies a crash mid-[rewrite] leaves beside [file], each a full copy of the log. */
    fun sweepLeftovers(file: File) {
        file.parentFile?.let { sweepTempFiles(it, TEMP_PREFIX) }
    }

    private fun lines(events: List<DiagnosticsEvent>): String =
        events.joinToString(separator = "") { json.encodeToString(DiagnosticsEvent.serializer(), it) + "\n" }

    private fun endsMidLine(file: File): Boolean {
        if (!file.exists() || file.length() == 0L) return false
        return RandomAccessFile(file, "r").use { raf ->
            raf.seek(raf.length() - 1)
            raf.read() != '\n'.code
        }
    }
}
