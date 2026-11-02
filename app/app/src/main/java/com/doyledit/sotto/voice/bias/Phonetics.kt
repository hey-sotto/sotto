// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.bias

import kotlin.math.max

/**
 * Sound-alike measures for names (issue #450), shared by the transcript name correction and the
 * contact resolver.
 *
 * [metaphone] is Lawrence Philips' original Metaphone as the `jellyfish` library computes it,
 * because the thresholds here (0.34 for a rewrite, 0.1 for a rival) were measured with that
 * implementation over the STT benchmark in the #450 investigation. A different Metaphone
 * variant would move every distance and quietly change which names get rewritten, so the
 * port is pinned to jellyfish's output word for word by `PhoneticsTest`.
 */
object Phonetics {
    private const val VOWELS = "aeiou"

    /**
     * The Metaphone code of [word], uppercase, such as `MM` for `MOM` and `JN` for `JOHN`.
     *
     * Arguments:
     *     word: Letters only (spaces separate words); anything else is skipped.
     */
    fun metaphone(word: String): String {
        var text = word.lowercase()
        if (SILENT_FIRST_LETTER.any { text.startsWith(it) }) text = text.substring(1)
        val out = StringBuilder()
        var i = 0
        while (i < text.length) {
            val c = text[i]
            val next = text.getOrNull(i + 1)
            if (c == next && c != 'c') {
                i++
                continue
            }
            i += encodeLetter(text, i, out)
            i++
        }
        return out.toString().uppercase()
    }

    /**
     * Encode the letter at [i] of [text] into [out]. Returns how many following letters the
     * rule consumed as well (the `h` of `ch`, the `io` of `sio`), which the caller skips.
     */
    @Suppress("CyclomaticComplexMethod", "LongMethod")
    private fun encodeLetter(
        text: String,
        i: Int,
        out: StringBuilder,
    ): Int {
        val c = text[i]
        val prev = text.getOrNull(i - 1)
        val next = text.getOrNull(i + 1)
        val nextNext = text.getOrNull(i + 2)
        var skip = 0
        when (c) {
            'a', 'e', 'i', 'o', 'u' -> if (i == 0 || prev == ' ') out.append(c)
            // A trailing "mb" is silent ("bomb").
            'b' -> if (!(prev == 'm' && next == null)) out.append('b')
            'c' ->
                when {
                    (next == 'i' && nextNext == 'a') || next == 'h' -> out.append('x').also { skip = 1 }
                    next.isIn("iey") -> out.append('s').also { skip = 1 }
                    else -> out.append('k')
                }
            'd' ->
                if (next == 'g' && nextNext.isIn("iey")) {
                    out.append('j')
                    skip = 2
                } else {
                    out.append('t')
                }
            'f', 'j', 'l', 'm', 'n', 'r' -> out.append(c)
            'g' ->
                when {
                    next.isIn("iey") -> out.append('j')
                    next == 'h' && !nextNext.isIn(VOWELS) -> skip = 1
                    next == 'n' && nextNext == null -> skip = 1
                    else -> out.append('k')
                }
            'h' -> if (i == 0 || next.isIn(VOWELS) || !prev.isIn(VOWELS)) out.append('h')
            'k' -> if (i == 0 || prev != 'c') out.append('k')
            'p' -> if (next == 'h') out.append('f').also { skip = 1 } else out.append('p')
            'q' -> out.append('k')
            's' ->
                when {
                    next == 'h' -> out.append('x').also { skip = 1 }
                    next == 'i' && nextNext.isIn("oa") -> out.append('x').also { skip = 2 }
                    else -> out.append('s')
                }
            't' ->
                when {
                    next == 'i' && nextNext.isIn("oa") -> out.append('x')
                    next == 'h' -> out.append('0').also { skip = 1 }
                    next != 'c' || nextNext != 'h' -> out.append('t')
                }
            'v' -> out.append('f')
            'w' ->
                when {
                    i == 0 && next == 'h' -> out.append('w').also { skip = 1 }
                    next.isIn(VOWELS) -> out.append('w')
                }
            'x' ->
                when {
                    i != 0 -> out.append("ks")
                    next == 'h' || (next == 'i' && nextNext.isIn("oa")) -> out.append('x')
                    else -> out.append('s')
                }
            'y' -> if (next.isIn(VOWELS)) out.append('y')
            'z' -> out.append('s')
            ' ' -> if (out.isNotEmpty() && out.last() != ' ') out.append(' ')
        }
        return skip
    }

    /** The Levenshtein edit distance between [a] and [b]. */
    fun levenshtein(
        a: String,
        b: String,
    ): Int {
        var previous = IntArray(b.length + 1) { it }
        var current = IntArray(b.length + 1)
        for (i in 1..a.length) {
            current[0] = i
            for (j in 1..b.length) {
                val substitution = previous[j - 1] + if (a[i - 1] == b[j - 1]) 0 else 1
                current[j] = minOf(previous[j] + 1, current[j - 1] + 1, substitution)
            }
            val swap = previous
            previous = current
            current = swap
        }
        return previous[b.length]
    }

    /**
     * How far apart two spellings sound, from 0 (identical) to 1: the mean of the Metaphone
     * distance and the spelling distance, each normalized by the longer side. `MUM` to `MOM`
     * is 0.17, `MAN` to `MOM` is 0.58.
     */
    fun distance(
        a: String,
        b: String,
    ): Double {
        val codeA = metaphone(a)
        val codeB = metaphone(b)
        val phonetic = levenshtein(codeA, codeB).toDouble() / max(max(codeA.length, codeB.length), 1)
        val spelling = levenshtein(a, b).toDouble() / max(max(a.length, b.length), 1)
        return (phonetic + spelling) / 2
    }

    /**
     * Whether [a] and [b] are two spellings of one sound: different, with an equal Metaphone code
     * and at most one letter apart. `JOHN`/`JON` and `SARAH`/`SARA` are; `JANE`/`JOHN` are not.
     * Case is ignored.
     */
    fun homophone(
        a: String,
        b: String,
    ): Boolean {
        val left = a.uppercase()
        val right = b.uppercase()
        return left != right && metaphone(left) == metaphone(right) && levenshtein(left, right) <= 1
    }

    private val SILENT_FIRST_LETTER = listOf("kn", "gn", "pn", "wr", "ae")

    private fun Char?.isIn(letters: String): Boolean = this != null && this in letters
}
