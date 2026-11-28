// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

@file:Suppress(
    "ReturnCount",
    "CyclomaticComplexMethod",
    "TooManyFunctions",
    "ComplexCondition",
    "LoopWithTooManyJumpStatements",
)

package com.doyledit.sotto.fastpath

/**
 * The counts, units and durations of the fast-path grammar (design section 1).
 *
 * A count is one word from one to nineteen, a tens word, a tens word plus one to nine, or the
 * digits 1 to 99 with no leading zero. Never zero. Agreement between count and unit is not
 * enforced. This mirrors the grammar reading recorded in `docs/specs/fast-path.json`.
 */
internal class FastPathNumbers(words: FastPathContract.NumberWords) {
    private val ones = words.ones
    private val tens = words.tens

    /** Every one-word number the screen's `and` exception accepts as a count. */
    val numberWords: Set<String> = ones.keys + tens.keys

    /** The seconds in a unit word and whether the word is singular. */
    data class Unit(val seconds: Int, val singular: Boolean)

    /**
     * A count of one to ninety nine from one or two words, or null.
     *
     * Arguments:
     *   words: The candidate words.
     */
    fun count(words: List<String>): Int? =
        when (words.size) {
            1 -> digitCount(words[0]) ?: ones[words[0]] ?: tens[words[0]]
            2 -> twoWordCount(words[0], words[1])
            else -> null
        }

    /** The value of a word from one to nineteen, or null. */
    fun onesValue(word: String): Int? = ones[word]

    /** The value of an all-digit word (any Unicode decimal digit), or null. */
    fun digitsValue(word: String): Int? =
        if (word.isNotEmpty() && word.length <= 2 && word.all { Character.isDigit(it) }) {
            word.fold(0) { acc, ch -> acc * TEN + Character.digit(ch, TEN) }
        } else {
            null
        }

    private fun twoWordCount(
        first: String,
        second: String,
    ): Int? {
        val tensValue = tens[first] ?: return null
        val onesValue = ones[second] ?: return null
        return if (onesValue < TEN) tensValue + onesValue else null
    }

    private fun digitCount(word: String): Int? {
        if (word.isEmpty() || word.length > 2 || word[0] !in '1'..'9') return null
        if (word.length == 2 && !Character.isDigit(word[1])) return null
        return word.fold(0) { acc, ch -> acc * TEN + Character.digit(ch, TEN) }
    }

    /** True when [word] is all digits with a value of 1 to 99 (a leading zero is allowed). */
    fun isDigitCount(word: String): Boolean {
        if (word.isEmpty() || !word.all { Character.isDigit(it) }) return false
        val value = word.fold(0L) { acc, ch -> minOf(acc * TEN + Character.digit(ch, TEN), CAP) }
        return value in 1..MAX_COUNT.toLong()
    }

    /**
     * The unit a word names, or null.
     *
     * Arguments:
     *   word: A candidate unit word, singular or plural.
     */
    fun unit(word: String): Unit? {
        val singular = if (word.endsWith("s")) word.dropLast(1) else word
        val seconds = UNIT_SECONDS[singular] ?: return null
        return Unit(seconds, word == singular)
    }

    private fun inBounds(
        count: Int,
        unitSeconds: Int,
    ) = count in 1..(if (unitSeconds == HOUR) MAX_HOURS else MAX_COUNT)

    private fun counted(
        words: List<String>,
        unit: Unit,
    ): Int? =
        if (words == listOf("a") || words == listOf("an")) {
            if (unit.singular) 1 else null
        } else {
            count(words)
        }

    /**
     * Seconds for a leading count and unit word, where `a` or `an` counts as one before a singular unit.
     *
     * Arguments:
     *   countWords: The words of the count.
     *   unitWord: The unit word.
     */
    fun countUnitSeconds(
        countWords: List<String>,
        unitWord: String,
    ): Int? {
        val unit = unit(unitWord) ?: return null
        val count = counted(countWords, unit) ?: return null
        return if (inBounds(count, unit.seconds)) count * unit.seconds else null
    }

    private fun plainCountSeconds(
        countWords: List<String>,
        unitWord: String,
    ): Int? {
        val unit = unit(unitWord) ?: return null
        val count = count(countWords) ?: return null
        return if (inBounds(count, unit.seconds)) count * unit.seconds else null
    }

    /** The total when it is within one second to a day, else null. */
    fun total(seconds: Int?): Int? = seconds?.takeIf { it in 1..DAY }

    /**
     * The six `{duration}` forms of design section 1; null when no form fits.
     *
     * Arguments:
     *   words: The candidate words.
     */
    fun parseDuration(words: List<String>): Int? {
        val n = words.size
        if (n >= 2) {
            countUnitSeconds(words.dropLast(1), words.last())?.let { return total(it) }
        }
        if (n == 5 && words[0] in ARTICLES_AND_ONE && words[1] in HOUR_OR_MINUTE && words.drop(2) == AND_A_HALF) {
            return total(UNIT_SECONDS.getValue(words[1]) * 3 / 2)
        }
        if (n >= 5 && words.subList(n - 4, n - 1) == AND_A_HALF && words.last() in HOURS_OR_MINUTES) {
            val count = count(words.take(n - 4))
            val unit = unit(words.last())
            if (count != null && unit != null && inBounds(count, unit.seconds)) {
                return total(count * unit.seconds + unit.seconds / 2)
            }
        }
        if (words == listOf("half", "an", "hour")) return HALF_HOUR
        if (words == listOf("half", "a", "minute")) return HALF_MINUTE
        return compound(words, "hour", "minute") ?: compound(words, "minute", "second")
    }

    private fun compound(
        words: List<String>,
        big: String,
        small: String,
    ): Int? {
        for (k in 1 until words.size - 1) {
            val first = unit(words[k])
            if (first == null || first.seconds != UNIT_SECONDS.getValue(big)) continue
            var rest = words.drop(k + 1)
            if (rest.firstOrNull() == "and") rest = rest.drop(1)
            if (rest.size < 2) continue
            val second = unit(rest.last())
            if (second == null || second.seconds != UNIT_SECONDS.getValue(small)) continue
            val a = countUnitSeconds(words.take(k), words[k])
            val b = plainCountSeconds(rest.dropLast(1), rest.last())
            if (a != null && b != null) return total(a + b)
        }
        return null
    }

    private companion object {
        const val TEN = 10
        const val CAP = 1000L
        const val MAX_COUNT = 99
        const val MAX_HOURS = 24
        const val HOUR = 3600
        const val DAY = 86_400
        const val HALF_HOUR = 1800
        const val HALF_MINUTE = 30
        val UNIT_SECONDS = mapOf("second" to 1, "minute" to 60, "hour" to HOUR)
        val ARTICLES_AND_ONE = setOf("a", "an", "one")
        val HOUR_OR_MINUTE = setOf("minute", "hour")
        val HOURS_OR_MINUTES = setOf("minutes", "hours")
        val AND_A_HALF = listOf("and", "a", "half")
    }
}
