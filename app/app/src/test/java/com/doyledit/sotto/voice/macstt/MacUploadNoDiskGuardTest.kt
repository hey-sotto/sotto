// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.macstt

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/**
 * A source guard for the privacy rule of the Mac upload (`docs/specs/audio.md` section 12): raw
 * speech stays in memory. Nothing in this package may touch the file system, mux to a file, or
 * write to the platform log. Counts and outcome names go through `UploadLog` only.
 */
class MacUploadNoDiskGuardTest {
    private val forbidden =
        listOf(
            """java\.io\.File""",
            """java\.nio\.file""",
            """\bFile\(""",
            """\bFileOutputStream\b""",
            """\bFileInputStream\b""",
            """\bRandomAccessFile\b""",
            """\bcreateTempFile\b""",
            """\bcacheDir\b""",
            """\bfilesDir\b""",
            """\bopenFileOutput\b""",
            """\bMediaMuxer\b""",
            """\bsetOutputFile\b""",
            """android\.util\.Log""",
            """\bLog\.""",
            """\bprintln\(""",
            """\bTimber\b""",
        ).map { Regex(it) }

    private fun violations(source: String) =
        source
            .lines()
            .filterNot { line -> listOf("//", "*", "/*").any { line.trimStart().startsWith(it) } }
            .filter { line -> forbidden.any { it.containsMatchIn(line) } }

    @Test
    fun theMainSourcesTouchNeitherDiskNorThePlatformLog() {
        val dir = File("src/main/java/com/doyledit/sotto/voice/macstt")
        val files = dir.listFiles { f -> f.extension == "kt" }!!
        assertTrue("no sources found", files.size >= 5)
        for (file in files) {
            assertEquals("${file.name} touches disk or the log", emptyList<String>(), violations(file.readText()))
        }
    }

    @Test
    fun theGuardCatchesTheCallsItIsMeantToStop() {
        assertEquals(1, violations("val f = File(cacheDir, \"a.ogg\")").size)
        assertEquals(1, violations("import java.io.FileOutputStream").size)
        assertEquals(1, violations("Log.d(\"x\", text)").size)
        assertEquals(0, violations("// File( is not allowed").size)
        assertEquals(0, violations("private val log: UploadLog = UploadLog.None,").size)
    }
}
