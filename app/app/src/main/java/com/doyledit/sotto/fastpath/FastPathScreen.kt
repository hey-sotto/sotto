// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

@file:Suppress("ReturnCount")

package com.doyledit.sotto.fastpath

import java.text.Normalizer
import java.util.regex.Pattern

/**
 * The outcome of the shared screen.
 *
 * Arguments:
 *   passes: True when the text survives every step.
 *   step: The declining step (`line_break`, `punctuation`, `empty`, `length`, `veto`, `contact`),
 *     or null when it passes.
 *   word: The first vetoed word or contact word, for those declines.
 *   remainder: The words left after stripping, space joined, when it passes.
 */
data class FastPathScreenResult(
    val passes: Boolean,
    val step: String? = null,
    val word: String? = null,
    val remainder: String? = null,
)

/**
 * The shared screen of design section 5, built from the data file's `screen` section.
 *
 * It follows the Mac's rulings recorded in the file: NFKC after mapping apostrophe look-alikes,
 * sentence punctuation only at the very end (digit joiners exempt), line breaks decline, dotted
 * meridiems read as `am` and `pm`, one polite prefix and one suffix stripped, at most 14 words,
 * and the veto list with its narrow `and` exception for durations.
 *
 * Arguments:
 *   contract: The parsed data file.
 *   numbers: The number-word reader.
 *   compile: Builds the dotted-meridiem pattern. Production keeps the default; only a JVM test may
 *     pass a compiler that adds `UNICODE_CHARACTER_CLASS`, which ART rejects.
 */
internal class FastPathScreen(
    contract: FastPathContract,
    private val numbers: FastPathNumbers,
    compile: (String) -> Pattern = Pattern::compile,
) {
    private val spec = contract.screen
    private val norm = spec.normalization
    private val prefixes = spec.politePrefixes.map { it.split(" ") }
    private val suffixes = spec.politeSuffixes.map { it.split(" ") }
    private val veto = spec.veto.values.flatten().toSet()
    private val lookalikes = norm.apostropheLookalikes.toSet()

    // No flags here: Android's Pattern throws for UNICODE_CHARACTER_CLASS and CANON_EQ, and ICU is already
    // Unicode-aware. The JDK is not, so the JVM tests inject a [compile] that sets the flag (see
    // `FastPathFixture`). `FastPathRegexFlagGuardTest` and `FastPathInstrumentedTest` hold this.
    private val dotted = compile(norm.dottedMeridiemPattern)

    /**
     * Step 1 of the screen: lowercase words, apostrophes kept only between letters.
     *
     * Arguments:
     *   text: Raw text.
     */
    fun normalize(text: String): List<String> {
        val mapped = text.map { if (it in lookalikes) '\'' else it }.joinToString("")
        val cps = Normalizer.normalize(mapped, Normalizer.Form.NFKC).lowercase().codePoints().toArray()
        val out = StringBuilder()
        for (i in cps.indices) {
            val cp = cps[i]
            if (cp == APOSTROPHE) {
                val keep = i > 0 && Character.isLetter(cps[i - 1]) && i + 1 < cps.size && Character.isLetter(cps[i + 1])
                out.append(if (keep) '\'' else ' ')
            } else {
                out.appendCodePoint(if (Character.isLetterOrDigit(cp)) cp else SPACE)
            }
        }
        return out.split(' ').filter { it.isNotEmpty() }
    }

    /**
     * Run the screen on a raw message.
     *
     * Arguments:
     *   text: The raw transcript or typed message.
     */
    fun run(text: String): FastPathScreenResult {
        innerDecline(text)?.let { return FastPathScreenResult(false, step = it) }
        val words = strip(normalize(text))
        if (words.isEmpty()) return FastPathScreenResult(false, step = "empty")
        if (words.size > spec.maxWords) return FastPathScreenResult(false, step = "length")
        for (i in words.indices) {
            val word = words[i]
            if (word.endsWith(spec.vetoContractionSuffix)) return FastPathScreenResult(false, "veto", word)
            if (word in veto && !(word == "and" && andJoinsDuration(words, i))) {
                return FastPathScreenResult(false, "veto", word)
            }
        }
        return FastPathScreenResult(true, remainder = words.joinToString(" "))
    }

    private fun strip(input: List<String>): List<String> {
        var words = input
        prefixes.firstOrNull { words.size >= it.size && words.take(it.size) == it }?.let { words = words.drop(it.size) }
        suffixes.firstOrNull { words.size >= it.size && words.takeLast(it.size) == it }?.let {
            words = words.dropLast(it.size)
        }
        return words
    }

    private fun innerDecline(text: String): String? {
        val lowered = Normalizer.normalize(text, Normalizer.Form.NFKC).lowercase()
        val body = pyStrip(dotted.matcher(lowered).replaceAll("\$1m"))
        if (body.any { it in norm.lineBreaks }) return "line_break"
        val trimmed = body.trimEnd { it in norm.sentencePunctuation }
        val cps = trimmed.codePoints().toArray()
        for (i in cps.indices) {
            val ch = cps[i]
            if (ch >= Character.MIN_SUPPLEMENTARY_CODE_POINT || ch.toChar() !in norm.sentencePunctuation) continue
            val joined =
                ch.toChar() in norm.digitJoiners &&
                    i > 0 && i < cps.size - 1 &&
                    Character.isDigit(cps[i - 1]) && Character.isDigit(cps[i + 1])
            if (!joined) return "punctuation"
        }
        return null
    }

    private fun andJoinsDuration(
        words: List<String>,
        i: Int,
    ): Boolean {
        val before = words.getOrElse(i - 1) { "" }
        val after = words.getOrElse(i + 1) { "" }
        if (words.drop(i + 1).take(2) == listOf("a", "half")) {
            val tail = words.drop(i + 3)
            return if (before in UNITS) tail.isEmpty() else isCount(before) && tail.size == 1 && tail[0] in UNITS
        }
        return before in UNITS && isCount(after)
    }

    private fun isCount(word: String) = word in numbers.numberWords || numbers.isDigitCount(word)

    private companion object {
        const val APOSTROPHE = '\''.code
        const val SPACE = ' '.code
        val UNITS = setOf("hour", "hours", "minute", "minutes")

        /** Python's `str.strip()`: whitespace by `isspace`, which includes the C1 line break. */
        fun pyStrip(text: String): String = text.trim(::isPySpace)

        private fun isPySpace(ch: Char) = ch.isWhitespace() || Character.isSpaceChar(ch) || ch == '\u0085'
    }
}
