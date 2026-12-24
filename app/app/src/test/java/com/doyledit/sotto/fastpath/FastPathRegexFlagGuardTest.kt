// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.fastpath

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/**
 * A guard for the bug that kept every quick command off the phone: Android's `java.util.regex.Pattern`
 * throws IllegalArgumentException for `UNICODE_CHARACTER_CLASS` and `CANON_EQ`, while the JDK that
 * runs the unit tests accepts both, so no JVM test can see the throw. Nothing under `src/main` may
 * pass either flag (by name or as a numeric literal) to `Pattern.compile` or a `Regex`.
 * The instrumented corpus test (`FastPathInstrumentedTest`) is the check that runs on ART.
 */
class FastPathRegexFlagGuardTest {
    private val flagNames = listOf("UNICODE_CHARACTER_CLASS", "CANON_EQ")

    // CANON_EQ is 128 and UNICODE_CHARACTER_CLASS is 256.
    private val rejectedBits = 128 or 256
    private val numericFlag = Regex("""Pattern\.compile\([^,()]*,\s*(0x[0-9a-fA-F]+|\d+)\s*\)""")

    private fun isComment(line: String): Boolean {
        val t = line.trimStart()
        return t.startsWith("//") || t.startsWith("*") || t.startsWith("/*")
    }

    private fun offends(line: String): Boolean {
        if (isComment(line)) return false
        val literal = numericFlag.find(line)?.groupValues?.get(1)
        val value = literal?.let { if (it.startsWith("0x")) it.drop(2).toInt(16) else it.toInt() } ?: 0
        return flagNames.any { it in line } || value and rejectedBits != 0
    }

    @Test
    fun noMainSourcePassesARegexFlagAndroidRejects() {
        val offenders =
            File("src/main/java").walkTopDown()
                .filter { it.extension == "kt" || it.extension == "java" }
                .flatMap { f ->
                    f.readLines().withIndex()
                        .filter { (_, line) -> offends(line) }
                        .map { (i, _) -> "${f.path}:${i + 1}" }
                }
                .toList()
        assertEquals("flags Android's Pattern rejects", emptyList<String>(), offenders)
    }

    @Test
    fun theGuardSeesTheFlagsByNameAndByNumber() {
        assertTrue(offends("val p = Pattern.compile(x, Pattern.UNICODE_CHARACTER_CLASS)"))
        assertTrue(offends("val p = Pattern.compile(x, Pattern.CANON_EQ or Pattern.CASE_INSENSITIVE)"))
        assertTrue(offends("val p = Pattern.compile(x, 256)"))
        assertTrue(offends("val p = Pattern.compile(x, 0x80)"))
        assertTrue(offends("val p = Pattern.compile(x, 130)"))
    }

    @Test
    fun theGuardLeavesSafeFlagsAndCommentsAlone() {
        assertTrue(!offends("val p = Pattern.compile(x)"))
        assertTrue(!offends("val p = Pattern.compile(x, Pattern.CASE_INSENSITIVE)"))
        assertTrue(!offends("val p = Pattern.compile(x, 2)"))
        assertTrue(!offends("    // never pass UNICODE_CHARACTER_CLASS"))
        assertTrue(!offends("     * CANON_EQ is rejected"))
    }
}
