// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

@file:Suppress("ReturnCount", "CyclomaticComplexMethod")

package com.doyledit.sotto.fastpath

import java.time.LocalTime

/**
 * The `{clock}` slot: alarm times with or without a meridiem (design section 1).
 *
 * [parse] returns every minute-of-day a phrase can mean; [resolve] picks the one that comes next
 * after the phone's clock. With no meridiem and an hour of 1 to 12 there are two readings.
 */
internal class FastPathClock(
    private val spec: FastPathContract.GrammarSpec,
    private val numbers: FastPathNumbers,
) {
    private val meridiems = spec.meridiem.phrases.map { it.phrase.split(" ") to it }

    /**
     * Every minute of the day the words can mean, or null when they are not a clock.
     *
     * Arguments:
     *   words: The candidate words.
     */
    fun parse(words: List<String>): List<Int>? {
        if (words == listOf("noon")) return listOf(spec.clock.noon * MINUTES_PER_HOUR)
        if (words == listOf("midnight")) return listOf(spec.clock.midnight * MINUTES_PER_HOUR)
        val found = sortedSetOf<Int>()
        found += body(words, null)
        for ((phrase, meridiem) in meridiems) {
            if (words.size > phrase.size && words.takeLast(phrase.size) == phrase) {
                found += body(words.dropLast(phrase.size), meridiem)
            }
        }
        return found.toList().ifEmpty { null }
    }

    /**
     * The candidate that comes next strictly after [now] (at the same minute, the other reading).
     *
     * Arguments:
     *   candidates: Minutes of the day from [parse].
     *   now: The phone's local time.
     *
     * Returns:
     *   The chosen time as `HH:MM`.
     */
    fun resolve(
        candidates: List<Int>,
        now: LocalTime,
    ): String {
        val current = now.hour * MINUTES_PER_HOUR + now.minute
        val minutes = candidates.minBy { distance(it, current) }
        return "%02d:%02d".format(minutes / MINUTES_PER_HOUR, minutes % MINUTES_PER_HOUR)
    }

    private fun distance(
        candidate: Int,
        current: Int,
    ): Int = Math.floorMod(candidate - current, DAY_MINUTES).let { if (it == 0) DAY_MINUTES else it }

    private fun hour24(
        hour: Int,
        meridiem: FastPathContract.MeridiemPhrase,
    ): Int? =
        when {
            hour in meridiem.midnightHours -> 0
            hour !in meridiem.hours -> null
            else -> hour % TWELVE + if (meridiem.period == "PM") TWELVE else 0
        }

    private fun bases(
        hour: Int,
        meridiem: FastPathContract.MeridiemPhrase?,
    ): List<Int> =
        if (meridiem == null) {
            listOf(hour % TWELVE * MINUTES_PER_HOUR, (hour % TWELVE + TWELVE) * MINUTES_PER_HOUR)
        } else {
            listOfNotNull(hour24(hour, meridiem)?.let { it * MINUTES_PER_HOUR })
        }

    private fun hourOf(word: String): Int? = numbers.count(listOf(word))?.takeIf { it in 1..TWELVE }

    private fun body(
        body: List<String>,
        meridiem: FastPathContract.MeridiemPhrase?,
    ): Set<Int> {
        val out = mutableSetOf<Int>()
        if (body.isEmpty()) return out

        fun add(
            hour: Int,
            offset: Int,
            minutes: Int = 0,
        ) {
            for (base in bases(hour, meridiem)) out += Math.floorMod(base + minutes + offset, DAY_MINUTES)
        }
        val hour = hourOf(body[0])
        if (hour != null && (body.size == 1 || body.drop(1) == listOf("o'clock"))) add(hour, 0)
        if (hour != null && body.size > 1) minutesOf(body.drop(1))?.let { add(hour, 0, it) }
        if (body.size == 3 && (body[1] == "past" || body[1] == "to")) {
            val h = hourOf(body[2])
            if (h != null) {
                when {
                    body[0] == "half" && body[1] == "past" -> add(h, HALF)
                    body[0] == "quarter" && body[1] == "past" -> add(h, QUARTER)
                    body[0] == "quarter" && body[1] == "to" -> add(h, -QUARTER)
                }
            }
        }
        if (meridiem == null) out += twentyFourHour(body)
        return out
    }

    private fun twentyFourHour(body: List<String>): Set<Int> {
        val out = mutableSetOf<Int>()
        for (k in 1..2) {
            val big = numbers.count(body.take(k))
            if (big == null || big !in FIRST_24..LAST_24) continue
            if (body.size == k) {
                out += big * MINUTES_PER_HOUR
            } else {
                minutesOf(body.drop(k))?.let { out += big * MINUTES_PER_HOUR + it }
            }
        }
        return out
    }

    /** `{mm}`: `oh` plus one to nine, ten to fifty nine in words or two digits `01` to `59`. */
    private fun minutesOf(words: List<String>): Int? {
        if (words.size == 1 && TWO_DIGIT_MINUTES.matches(words[0])) return numbers.digitsValue(words[0])
        if (words.size == 2 && words[0] == "oh") return numbers.onesValue(words[1])?.takeIf { it < TEN }
        val count = numbers.count(words)
        val isDigits = words.size == 1 && words[0].all { Character.isDigit(it) }
        return count?.takeIf { it in TEN..LAST_MINUTE && !isDigits }
    }

    private companion object {
        const val MINUTES_PER_HOUR = 60
        const val DAY_MINUTES = 1440
        const val TWELVE = 12
        const val TEN = 10
        const val HALF = 30
        const val QUARTER = 15
        const val FIRST_24 = 13
        const val LAST_24 = 23
        const val LAST_MINUTE = 59
        val TWO_DIGIT_MINUTES = Regex("(0[1-9]|[1-5]\\p{Nd})")
    }
}
