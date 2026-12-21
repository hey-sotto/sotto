// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.macstt

import java.text.Normalizer

/**
 * Turns the Mac recognizer's punctuated, cased text into the zipformer's form: uppercase, no
 * punctuation, numbers and currency as words, accents folded (`docs/specs/audio.md` section 12.5).
 * The name corrector and the fast-path matcher read that form as `rawFull`.
 *
 * Pure and total: [normalize] never throws, and [normalizeOrNull] says when nothing is left.
 */
@Suppress("TooManyFunctions") // one small pure rewrite per spoken form (money, time, ordinal, ...)
object MacTextNormalizer {
    private val ones =
        listOf(
            "ZERO", "ONE", "TWO", "THREE", "FOUR", "FIVE", "SIX", "SEVEN", "EIGHT", "NINE", "TEN", "ELEVEN",
            "TWELVE", "THIRTEEN", "FOURTEEN", "FIFTEEN", "SIXTEEN", "SEVENTEEN", "EIGHTEEN", "NINETEEN",
        )
    private val tens = listOf("", "", "TWENTY", "THIRTY", "FORTY", "FIFTY", "SIXTY", "SEVENTY", "EIGHTY", "NINETY")
    private val ordinalWords =
        mapOf(
            "ONE" to "FIRST",
            "TWO" to "SECOND",
            "THREE" to "THIRD",
            "FIVE" to "FIFTH",
            "EIGHT" to "EIGHTH",
            "NINE" to "NINTH",
            "TWELVE" to "TWELFTH",
        )
    private val abbreviations =
        mapOf(
            "dr" to "DOCTOR",
            "mr" to "MISTER",
            "mrs" to "MISSUS",
            "ms" to "MISS",
            "st" to "SAINT",
            "jr" to "JUNIOR",
            "sr" to "SENIOR",
            "prof" to "PROFESSOR",
        )
    private val currencies = mapOf('$' to ("DOLLAR" to "CENT"), '€' to ("EURO" to "CENT"), '£' to ("POUND" to "PENNY"))
    private val meridiem = Regex("""\b([ap])\.?\s?m\b\.?""", RegexOption.IGNORE_CASE)
    private val clock = Regex("""\b(\d{1,2}):(\d{2})\b""")
    private val money = Regex("""([$€£])\s?(\d[\d,]*)(?:\.(\d{1,2}))?""")
    private val ordinal = Regex("""\b(\d{1,3})(st|nd|rd|th)\b""", RegexOption.IGNORE_CASE)
    private val percent = Regex("""(\d[\d,]*(?:\.\d+)?)\s?%""")
    private val number = Regex("""\d[\d,]*(?:\.\d+)?|\.\d+""")
    private val titleAbbreviation = Regex("""\b(${abbreviations.keys.joinToString("|")})\.""", RegexOption.IGNORE_CASE)

    /**
     * Normalize [text]. Returns an empty string when nothing speakable remains.
     *
     * Arguments:
     *     text: The Mac's transcription.
     */
    fun normalize(text: String): String {
        var out = fold(text)
        out = money.replace(out) { spellMoney(it) }
        out = clock.replace(out) { spellClock(it) }
        out = ordinal.replace(out) { spellOrdinal(it) }
        out = percent.replace(out) { " ${spellDecimal(it.groupValues[1])} PERCENT " }
        out = titleAbbreviation.replace(out) { " ${abbreviations.getValue(it.groupValues[1].lowercase())} " }
        out = meridiem.replace(out) { " ${it.groupValues[1].uppercase()} M " }
        out = number.replace(out) { " ${spellDecimal(it.value)} " }
        out = out.uppercase().replace(Regex("""[^A-Z' ]"""), " ")
        out = out.replace(Regex("""(^|\s)'+|'+(\s|$)"""), " ")
        return out.trim().replace(Regex("""\s+"""), " ")
    }

    /**
     * Like [normalize], but null when the result is empty (the caller falls back to the phone's text).
     *
     * Arguments:
     *     text: The Mac's transcription.
     */
    fun normalizeOrNull(text: String): String? = normalize(text).ifBlank { null }

    private fun fold(text: String): String =
        Normalizer.normalize(text, Normalizer.Form.NFKD).replace(Regex("""\p{M}+"""), "").replace('’', '\'')

    private fun spellMoney(match: MatchResult): String {
        val (symbol, amount, cents) = match.destructured
        val (major, minor) = currencies.getValue(symbol.single())
        val digitsOnly = amount.replace(",", "")
        val whole = digitsOnly.toLongOrNull()
        val words = whole?.let { spellInt(it) } ?: digits(digitsOnly)
        val parts = mutableListOf(plural(words, major, whole ?: Long.MAX_VALUE))
        if (cents.isNotEmpty()) {
            val value = (if (cents.length == 1) cents + "0" else cents).toLong()
            if (value > 0) parts += "AND ${plural(spellInt(value), minor, value)}"
        }
        return " ${parts.joinToString(" ")} "
    }

    private fun plural(
        words: String,
        unit: String,
        count: Long,
    ): String {
        val unitPlural = if (unit == "PENNY") "PENCE" else "${unit}S"
        return "$words ${if (count == 1L) unit else unitPlural}"
    }

    private fun spellClock(match: MatchResult): String {
        val (hour, minute) = match.destructured
        val minutes = minute.toInt()
        val hours = spellInt(hour.toLong())
        return when {
            minutes == 0 -> " $hours "
            minutes < TEN -> " $hours OH ${spellInt(minutes.toLong())} "
            else -> " $hours ${spellInt(minutes.toLong())} "
        }
    }

    private fun spellOrdinal(match: MatchResult): String {
        val words = spellInt(match.groupValues[1].toLong()).split(" ").toMutableList()
        val last = words.removeAt(words.lastIndex)
        words +=
            ordinalWords[last] ?: when {
                last.endsWith("Y") -> last.dropLast(1) + "IETH"
                else -> last + "TH"
            }
        return " ${words.joinToString(" ")} "
    }

    private fun spellDecimal(raw: String): String {
        val clean = raw.replace(",", "")
        val whole = clean.substringBefore('.')
        val fraction = clean.substringAfter('.', "")
        val number = whole.toLongOrNull()
        val head =
            when {
                whole.isEmpty() -> ""
                whole.length == 2 && whole[0] == '0' -> "OH ${spellInt(whole.substring(1).toLong())}"
                whole.length > 1 && whole[0] == '0' || number == null -> digits(whole)
                else -> spellInt(number)
            }
        return if (fraction.isEmpty()) head else "$head POINT ${digits(fraction)}".trim()
    }

    /** The spoken tail of a number: nothing when [rest] is zero, else [joiner] and its words. */
    private fun remainder(
        rest: Long,
        joiner: String = " ",
        words: (Long) -> String,
    ): String = if (rest == 0L) "" else joiner + words(rest)

    private fun digits(run: String): String = run.map { spellInt(it.digitToInt().toLong()) }.joinToString(" ")

    private fun spellInt(value: Long): String =
        when {
            value < TWENTY -> ones[value.toInt()]
            value < HUNDRED -> tens[(value / TEN).toInt()] + remainder(value % TEN) { ones[it.toInt()] }
            value < THOUSAND ->
                "${ones[(value / HUNDRED).toInt()]} HUNDRED" + remainder(value % HUNDRED, " AND ") { spellInt(it) }
            value < MILLION ->
                "${spellInt(value / THOUSAND)} THOUSAND" + remainder(value % THOUSAND) { spellInt(it) }
            value < BILLION ->
                "${spellInt(value / MILLION)} MILLION" + remainder(value % MILLION) { spellInt(it) }
            else -> value.toString().map { ones[it.digitToInt()] }.joinToString(" ")
        }

    private const val TEN = 10L
    private const val TWENTY = 20L
    private const val HUNDRED = 100L
    private const val THOUSAND = 1_000L
    private const val MILLION = 1_000_000L
    private const val BILLION = 1_000_000_000L
}
