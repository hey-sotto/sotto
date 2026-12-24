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
 * pass either flag (by name, as a numeric literal, or inline as `(?U)`) to `Pattern.compile` or a `Regex`.
 * The JVM tests may, through `FastPathFixture.unicodeCompile`, because the JDK needs it to match ICU and Python.
 * The instrumented corpus test (`FastPathInstrumentedTest`) is the check that runs on ART.
 */
class FastPathRegexFlagGuardTest {
    private val flagNames = listOf("UNICODE_CHARACTER_CLASS", "CANON_EQ")

    // CANON_EQ is 128 and UNICODE_CHARACTER_CLASS is 256.
    private val rejectedBits = 128 or 256

    // An inline flag group that turns on `U` (or the `u` of UNICODE_CASE, which the guard also bans):
    // (?U), (?u), (?iU), (?i-U:...). The JDK honours it and ART can throw.
    private val inlineFlag = Regex("""\(\?[a-zA-Z-]*[uU][a-zA-Z-]*[:)]""")
    private val number = Regex("""(?<![\w.])(?:0[xX][0-9a-fA-F]+|\d+)(?![\w.])""")

    /**
     * [text] with `//` and block comments blanked out, newlines kept so line numbers hold. Strings,
     * `"""` raw strings and char literals (`'"'`, `'\\"'`, `'\\\\'`) are stepped over whole, so a quote
     * inside one never flips the string state.
     */
    private fun withoutComments(text: String): String {
        val out = StringBuilder(text)
        var i = 0
        while (i < text.length) {
            i =
                when {
                    text.startsWith("\"\"\"", i) -> endOf(text, "\"\"\"", i + 3, 3)
                    text[i] == '"' -> endOfQuoted(text, i, '"')
                    text[i] == '\'' -> endOfQuoted(text, i, '\'')
                    text.startsWith("//", i) -> blank(out, text, i, endOf(text, "\n", i, 0)) + 1
                    text.startsWith("/*", i) -> blank(out, text, i, endOf(text, "*/", i, 2)) + 1
                    else -> i + 1
                }
        }
        return out.toString()
    }

    /** The index after the closing [quote] of the literal opening at [from], honouring backslash escapes. */
    private fun endOfQuoted(
        text: String,
        from: Int,
        quote: Char,
    ): Int {
        var i = from + 1
        while (i < text.length && text[i] != quote && text[i] != '\n') i += if (text[i] == '\\') 2 else 1
        return minOf(i + 1, text.length)
    }

    private fun endOf(
        text: String,
        marker: String,
        from: Int,
        width: Int,
    ): Int = text.indexOf(marker, from).let { if (it < 0) text.length else it + width }

    private fun blank(
        out: StringBuilder,
        text: String,
        from: Int,
        to: Int,
    ): Int {
        for (k in from until to) if (text[k] != '\n') out[k] = ' '
        return to - 1
    }

    /** The text between the parentheses of the call whose `(` is at [open], split on top-level commas. */
    private fun arguments(
        text: String,
        open: Int,
    ): List<String> {
        val args = mutableListOf<String>()
        var depth = 0
        var quote = false
        var start = open + 1
        var i = open
        while (i < text.length) {
            val c = text[i]
            when {
                quote ->
                    if (c == '\\') {
                        i++
                    } else if (c == '"') {
                        quote = false
                    }
                c == '"' -> quote = true
                c == '(' -> depth++
                c == ')' -> {
                    depth--
                    if (depth == 0) return args + text.substring(start, i)
                }
                c == ',' && depth == 1 -> {
                    args += text.substring(start, i)
                    start = i + 1
                }
            }
            i++
        }
        return args
    }

    /** [args] with call argument lists (`flagsFor(0x80)`) removed, leaving only literals that combine as flags. */
    private fun topLevel(args: String): String {
        val out = StringBuilder()
        var depth = 0
        for (c in args) {
            val isCall = c == '(' && out.isNotEmpty() && (out.last().isLetterOrDigit() || out.last() == '_')
            when {
                depth > 0 && c == ')' -> depth--
                depth > 0 && c == '(' -> depth++
                isCall -> depth = 1
                depth == 0 -> out.append(c)
            }
        }
        return out.toString()
    }

    private fun lineOf(
        text: String,
        index: Int,
    ) = text.take(index).count { it == '\n' } + 1

    /** The 1-based lines of [source] that pass a flag Android's Pattern rejects. */
    private fun offendingLines(source: String): List<Int> {
        val text = withoutComments(source)
        val hits = mutableSetOf<Int>()
        flagNames.forEach { name ->
            Regex(Regex.escape(name)).findAll(text).forEach { hits += lineOf(text, it.range.first) }
        }
        inlineFlag.findAll(text).forEach { hits += lineOf(text, it.range.first) }
        Regex("""Pattern\s*\.\s*compile\s*\(""").findAll(text).forEach { call ->
            val flags = topLevel(arguments(text, call.range.last).drop(1).joinToString(" "))
            val bad =
                number.findAll(flags).any {
                    val v = it.value
                    val value = if (v.startsWith("0x") || v.startsWith("0X")) v.drop(2).toLong(16) else v.toLong()
                    value and rejectedBits.toLong() != 0L
                }
            if (bad) hits += lineOf(text, call.range.first)
        }
        return hits.sorted()
    }

    private fun offends(source: String) = offendingLines(source).isNotEmpty()

    @Test
    fun noMainSourcePassesARegexFlagAndroidRejects() {
        val offenders =
            File("src/main/java").walkTopDown()
                .filter { it.extension == "kt" || it.extension == "java" }
                .flatMap { f -> offendingLines(f.readText()).map { "${f.path}:$it" } }
                .toList()
        assertEquals("flags Android's Pattern rejects", emptyList<String>(), offenders)
    }

    @Test
    fun theGuardSeesTheFlagsByNameAndByNumber() {
        assertTrue(offends("val p = Pattern.compile(x, Pattern.UNICODE_CHARACTER_CLASS)"))
        assertTrue(offends("val p = Pattern.compile(x, Pattern.CANON_EQ or Pattern.CASE_INSENSITIVE)"))
        assertTrue(offends("val p = Regex(x, RegexOption.CANON_EQ)"))
        assertTrue(offends("val p = Pattern.compile(x, 256)"))
        assertTrue(offends("val p = Pattern.compile(x, 0x80)"))
        assertTrue(offends("val p = Pattern.compile(x, 130)"))
    }

    @Test
    fun theGuardSeesAnInlineUnicodeFlag() {
        assertTrue(offends("""val p = Pattern.compile("(?U)" + x)"""))
        assertTrue(offends("""val p = Regex("(?u)\\w+")"""))
        assertTrue(offends("""val p = x.toRegex("(?iU)\\w")"""))
        assertTrue(offends("""val p = Pattern.compile("(?i-U:a)")"""))
        assertTrue(!offends("""val p = Pattern.compile("(?i)a(?:b)")"""))
    }

    @Test
    fun theGuardSeesAFlagOnAMultiLineCallOrAfterACompoundFirstArgument() {
        assertTrue(offends("val p = Pattern.compile(\n    x,\n    256,\n)"))
        assertTrue(offends("val p = Pattern.compile(\n    x,\n    Pattern.CANON_EQ,\n)"))
        assertTrue(offends("val p = Pattern.compile(build(a, b), 256)"))
        assertTrue(offends("""val p = Pattern.compile("a(b,c", 0x100)"""))
        assertTrue(offendingLines("val a = 1\nval p = Pattern.compile(\n  x,\n  256)") == listOf(2))
    }

    @Test
    fun theGuardLeavesSafeFlagsAndCommentsAlone() {
        assertTrue(!offends("val p = Pattern.compile(x)"))
        assertTrue(!offends("val p = Pattern.compile(x, Pattern.CASE_INSENSITIVE)"))
        assertTrue(!offends("val p = Pattern.compile(x, 2)"))
        assertTrue(!offends("val p = Pattern.compile(build(256, 3), 2)"))
        assertTrue(!offends("    // never pass UNICODE_CHARACTER_CLASS"))
        assertTrue(!offends("/**\n * CANON_EQ is rejected\n */\nval a = 1"))
        assertTrue(!offends("/* (?U) and\n   CANON_EQ */ val p = Pattern.compile(x)"))
    }

    @Test
    fun theGuardOnlyTestsStandaloneNumericLiterals() {
        assertTrue(!offends("val p = Pattern.compile(x, mask256)"))
        assertTrue(!offends("val p = Pattern.compile(x, flagsFor(0x80))"))
        assertTrue(!offends("val p = Pattern.compile(x, flags_128)"))
        assertTrue(offends("val p = Pattern.compile(x, 256)"))
        assertTrue(offends("val p = Pattern.compile(x, 0x100)"))
        assertTrue(offends("val p = Pattern.compile(x, 256 or 2)"))
        assertTrue(offends("val p = Pattern.compile(x, 2 or 0x80)"))
        assertTrue(offends("val p = Pattern.compile(x, 2 + 256)"))
        assertTrue(offends("val p = Pattern.compile(x, 2 | 256)"))
    }

    @Test
    fun commentBlankingSkipsCharLiteralsAndHandlesRawStrings() {
        assertTrue(!offends("val q = '\"'\n// never pass UNICODE_CHARACTER_CLASS\nval a = 1"))
        assertTrue(!offends("val q = '\\\\'\n// never pass CANON_EQ\nval a = 1"))
        assertTrue(!offends("val q = '\\\"'\n// never pass CANON_EQ\nval a = 1"))
        assertTrue(offends("val s = \"\"\"a // b\"\"\"\nval p = Pattern.compile(x, Pattern.CANON_EQ)"))
        assertTrue(offends("val s = \"\"\"\"quoted\" //\"\"\"\nval p = Pattern.compile(x, 256)"))
    }
}
