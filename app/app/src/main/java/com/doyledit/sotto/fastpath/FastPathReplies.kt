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

import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import java.time.LocalTime

/**
 * The spoken reply text of the fast path (design section 4), rendered from the data file's
 * `replies` section. The Mac renders the same sentences from the same file, so a reply never
 * depends on which side answered. Pure JVM.
 *
 * A reply is only ever built from fields the phone's own executor reported, and
 * [forToolResult] returns null unless every field it reads is present, typed, in range and
 * agrees with the call. A missed reply costs a model call; a wrong one is a lie.
 */
class FastPathReplies(contract: FastPathContract) {
    private val spec = contract.replies

    /** The words one to ninety nine are spelled with, from the file's number words. */
    private val numberNames: Map<Int, String> =
        buildMap {
            val words = contract.grammar.numberWords
            words.ones.forEach { (word, value) -> put(value, word) }
            words.tens.forEach { (tens, base) ->
                put(base, tens)
                words.ones.filterValues { it < TEN }.forEach { (ones, value) -> put(base + value, "$tens $ones") }
            }
        }

    /**
     * Spell a length of time from whole seconds, the one rule both sides use: hours, minutes,
     * seconds, zero parts left out, `and` before the last part.
     *
     * Arguments:
     *   seconds: A length from 1 to 86,400.
     *
     * Throws:
     *   IllegalArgumentException: When [seconds] is outside 1 to 86,400.
     */
    fun duration(seconds: Int): String {
        require(seconds in 1..DAY_SECONDS) { "a timer length is 1 to 86400 seconds, got $seconds" }
        val hours = seconds / HOUR
        val minutes = seconds % HOUR / MINUTE
        val secs = seconds % MINUTE
        val parts =
            listOf(hours to "hour", minutes to "minute", secs to "second")
                .filter { it.first > 0 }
                .map { (count, unit) -> "${spell(count)} $unit${if (count == 1) "" else "s"}" }
        if (parts.size <= 1) return parts.joinToString("")
        return parts.dropLast(1).joinToString(", ") + " and " + parts.last()
    }

    /** `Timer set for {duration}.` for a timer of [seconds]. */
    fun timer(seconds: Int): String = spec.timer.replace("{duration}", duration(seconds))

    /**
     * `Alarm set for {time}.`
     *
     * Arguments:
     *   time: The alarm as `HH:MM`, 24-hour.
     */
    fun alarm(time: String): String {
        val (hour, minute) = requireNotNull(parseClock(time, strict = true)) { "not a HH:MM time: $time" }
        return spec.alarm.replace("{time}", twelveHour(hour, minute))
    }

    /** The battery sentence, with `and charging` when [charging]. */
    fun battery(
        level: Int,
        charging: Boolean,
    ): String {
        require(level in 0..PERCENT_MAX) { "battery level out of range: $level" }
        return (if (charging) spec.batteryCharging else spec.battery).replace("{level}", level.toString())
    }

    /** `Flashlight on.` or `Flashlight off.` */
    fun flashlight(on: Boolean): String = if (on) spec.flashlightOn else spec.flashlightOff

    /**
     * The text recorded in the chat for a media success (the phone plays an earcon instead of speaking it).
     *
     * Arguments:
     *   action: `play`, `pause`, `stop`, `next` or `previous`.
     */
    fun media(action: String): String = requireNotNull(spec.media[action]) { "no media reply for $action" }

    /** `It's 6:42 PM.`, answered from the phone's own clock. */
    fun time(now: LocalTime): String = spec.time.replace("{time}", twelveHour(now.hour, now.minute))

    /**
     * `I couldn't {action}.` for an intent whose executor failed.
     *
     * Arguments:
     *   intent: The matched intent (every intent with a tool has an action phrase).
     */
    fun failure(intent: String): String {
        val action = requireNotNull(spec.failureActions[intent]) { "no failure phrase for $intent" }
        return spec.failure.replace("{action}", action)
    }

    /**
     * The reply for a match whose reply text depends only on the match (timer, alarm, flashlight, media).
     * Battery and time need state the match does not carry, so they return null here.
     *
     * Arguments:
     *   match: A match from [FastPathMatcher.match].
     */
    fun forMatch(match: FastPathMatch): String? =
        when (match.tool) {
            "set_timer" -> timer(match.arguments.getValue("duration_seconds") as Int)
            "set_alarm" -> alarm(match.arguments.getValue("time") as String)
            "toggle_flashlight" -> flashlight(match.arguments.getValue("on") as Boolean)
            "media_control" -> media(match.arguments.getValue("action") as String)
            else -> null
        }

    /**
     * Render a tool's plain success the way the Mac's template path does.
     *
     * Arguments:
     *   tool: The tool name.
     *   arguments: The arguments the tool ran with.
     *   output: What the executor reported.
     *   status: The result status; anything but `ok` gives null.
     *
     * Returns:
     *   The sentence, or null when the tool is not covered or the output does not support it.
     */
    fun forToolResult(
        tool: String,
        arguments: JsonObject,
        output: JsonElement,
        status: String = "ok",
    ): String? {
        if (status != "ok" || output !is JsonObject) return null
        return when (tool) {
            "set_timer" -> timerResult(arguments, output)
            "set_alarm" -> alarmResult(arguments, output)
            "get_battery" -> batteryResult(output)
            "toggle_flashlight" -> flashlightResult(arguments, output)
            "media_control" -> mediaResult(arguments, output)
            else -> null
        }
    }

    private fun timerResult(
        arguments: JsonObject,
        output: JsonObject,
    ): String? {
        val seconds = intOf(output["duration_seconds"])
        if (output["timer_set"].isTrue().not() || seconds == null) return null
        if (seconds !in 1..DAY_SECONDS || intOf(arguments["duration_seconds"]) != seconds) return null
        return timer(seconds.toInt())
    }

    private fun alarmResult(
        arguments: JsonObject,
        output: JsonObject,
    ): String? {
        val time = stringOf(output["time"])?.let { parseClock(it, strict = true) }
        if (output["alarm_set"].isTrue().not() || time == null) return null
        val asked = stringOf(arguments["time"])?.let { parseClock(it, strict = false) }
        if (asked != null && asked != time) return null
        return spec.alarm.replace("{time}", twelveHour(time.first, time.second))
    }

    private fun batteryResult(output: JsonObject): String? {
        val level = intOf(output["level_percent"])
        val charging = boolOf(output["charging"])
        if (level == null || level !in 0..PERCENT_MAX || charging == null) return null
        return battery(level.toInt(), charging)
    }

    private fun flashlightResult(
        arguments: JsonObject,
        output: JsonObject,
    ): String? {
        val on = boolOf(output["on"]) ?: return null
        return if (boolOf(arguments["on"]) == on) flashlight(on) else null
    }

    private fun mediaResult(
        arguments: JsonObject,
        output: JsonObject,
    ): String? {
        val action = stringOf(output["action"])
        if (output["dispatched"].isTrue().not() || action == null || action !in spec.media) return null
        val asked = stringOf(arguments["action"])
        return if (asked == action) media(action) else null
    }

    private fun stringOf(element: JsonElement?): String? = (element as? JsonPrimitive)?.takeIf { it.isString }?.content

    private fun JsonElement?.isTrue() = boolOf(this) == true

    private fun boolOf(element: JsonElement?): Boolean? =
        (element as? JsonPrimitive)?.takeIf { !it.isString }?.content?.let {
            when (it) {
                "true" -> true
                "false" -> false
                else -> null
            }
        }

    /** A JSON integer (not a float, bool or string), as Python's `type(value) is int`. */
    private fun intOf(element: JsonElement?): Long? {
        val primitive = element as? JsonPrimitive
        return if (primitive == null || primitive.isString) null else primitive.content.toLongOrNull()
    }

    private fun parseClock(
        value: String,
        strict: Boolean,
    ): Pair<Int, Int>? {
        val match = (if (strict) STRICT_CLOCK else LOOSE_CLOCK).matchEntire(value) ?: return null
        val hour = match.groupValues[1].toInt()
        val minute = match.groupValues[2].toInt()
        return if (hour <= LAST_HOUR && minute <= LAST_MINUTE) hour to minute else null
    }

    private fun twelveHour(
        hour: Int,
        minute: Int,
    ): String {
        val shown = if (hour % TWELVE_HOURS == 0) TWELVE_HOURS else hour % TWELVE_HOURS
        return "%d:%02d %s".format(shown, minute, if (hour < TWELVE_HOURS) "AM" else "PM")
    }

    private fun spell(value: Int): String = numberNames.getValue(value)

    private companion object {
        const val TEN = 10
        const val HOUR = 3600
        const val MINUTE = 60
        const val DAY_SECONDS = 86_400
        const val PERCENT_MAX = 100
        const val TWELVE_HOURS = 12
        const val LAST_HOUR = 23
        const val LAST_MINUTE = 59
        val STRICT_CLOCK = Regex("([0-9]{2}):([0-9]{2})")
        val LOOSE_CLOCK = Regex("([0-9]{1,2}):([0-9]{2})")
    }
}
