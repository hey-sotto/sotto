// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import android.content.Context
import android.content.Intent
import android.provider.AlarmClock
import com.doyledit.sotto.tools.ToolArguments.int
import com.doyledit.sotto.tools.ToolArguments.string
import kotlinx.coroutines.CancellationException
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import java.time.LocalDateTime
import java.time.LocalTime
import java.time.OffsetDateTime

/** A time of day for `set_alarm`, parsed from the tool argument (docs/specs/tools.md section 6). */
data class AlarmTime(val hour: Int, val minute: Int)

/**
 * Schedules a countdown timer or a time-of-day alarm through the platform clock (docs/specs/
 * tools.md section 6, `set_timer` and `set_alarm`). The on-device implementation fires the
 * `AlarmClock` intents; unit tests supply a fake so the executor's parsing and mapping run
 * without a clock app. Neither operation needs a dangerous runtime permission (`SET_ALARM` is a
 * normal, install-time permission), so there is no runtime gate here.
 */
interface AlarmScheduler {
    /** Start a countdown timer of [durationSeconds] with an optional [label]. */
    fun setTimer(
        durationSeconds: Int,
        label: String?,
    )

    /** Set an alarm for [hour]:[minute] (24-hour) with an optional [label]. */
    fun setAlarm(
        hour: Int,
        minute: Int,
        label: String?,
    )
}

/**
 * The on-device executor for `set_timer` and `set_alarm` (docs/specs/tools.md section 6). It
 * routes on the tool `name`: a timer parses `{duration_seconds, label?}`, an alarm parses
 * `{time, label?}` where `time` is 24-hour `HH:MM` or an ISO 8601 datetime. It reports
 * [ToolOutcome.Ok] once scheduled, or [ToolOutcome.Failed] on a malformed argument, an
 * unsupported tool, or a scheduling error.
 *
 * Arguments:
 *     scheduler: The clock-scheduling seam.
 */
class AlarmToolExecutor(private val scheduler: AlarmScheduler) : DeviceToolExecutor {
    override suspend fun execute(
        tool: String,
        arguments: JsonElement,
    ): ToolOutcome {
        val obj = ToolArguments.asObject(arguments) ?: return ToolOutcome.Failed("bad_arguments", "expected an object")
        return when (tool) {
            "set_timer" -> setTimer(obj)
            "set_alarm" -> setAlarm(obj)
            else -> ToolOutcome.Failed("unsupported_tool", "alarm executor does not run '$tool'")
        }
    }

    private fun setTimer(obj: JsonObject): ToolOutcome {
        val seconds = obj.int("duration_seconds")
        return when {
            seconds == null -> ToolOutcome.Failed("bad_arguments", "missing 'duration_seconds'")
            seconds < 1 -> ToolOutcome.Failed("bad_arguments", "'duration_seconds' must be at least 1")
            else -> scheduleTimer(seconds, obj.string("label"))
        }
    }

    private fun scheduleTimer(
        seconds: Int,
        label: String?,
    ): ToolOutcome =
        runCatching {
            scheduler.setTimer(seconds, label)
            ToolOutcome.Ok(
                buildJsonObject {
                    put("timer_set", true)
                    put("duration_seconds", seconds)
                },
            )
        }.getOrElse { mapFailure(it, "The timer could not be set.") }

    private fun setAlarm(obj: JsonObject): ToolOutcome {
        val raw = obj.string("time")
        val time = raw?.let { parseAlarmTime(it) }
        return when {
            raw == null -> ToolOutcome.Failed("bad_arguments", "missing 'time'")
            time == null -> ToolOutcome.Failed("bad_arguments", "unparseable time '$raw'")
            else -> scheduleAlarm(time, obj.string("label"))
        }
    }

    private fun scheduleAlarm(
        time: AlarmTime,
        label: String?,
    ): ToolOutcome =
        runCatching {
            scheduler.setAlarm(time.hour, time.minute, label)
            ToolOutcome.Ok(
                buildJsonObject {
                    put("alarm_set", true)
                    put("time", "%02d:%02d".format(time.hour, time.minute))
                },
            )
        }.getOrElse { mapFailure(it, "The alarm could not be set.") }

    private fun mapFailure(
        failure: Throwable,
        fallback: String,
    ): ToolOutcome {
        if (failure is CancellationException || failure !is Exception) throw failure
        return ToolOutcome.Failed("alarm_failed", failure.message ?: fallback)
    }

    companion object {
        /**
         * Parse an alarm `time` argument into a wall-clock [AlarmTime] (docs/specs/tools.md
         * section 6): 24-hour `HH:MM` (or `HH:MM:SS`) first, then an ISO 8601 datetime with or
         * without an offset, whose local time-of-day is used. Returns null when nothing parses.
         */
        fun parseAlarmTime(value: String): AlarmTime? {
            val time =
                runCatching { LocalTime.parse(value) }.getOrNull()
                    ?: runCatching { LocalDateTime.parse(value).toLocalTime() }.getOrNull()
                    ?: runCatching { OffsetDateTime.parse(value).toLocalTime() }.getOrNull()
            return time?.let { AlarmTime(it.hour, it.minute) }
        }

        /**
         * Build the production executor from a [context], firing the `AlarmClock` intents.
         * Registered under `set_timer` and `set_alarm` in the tool-loop graph.
         *
         * Arguments:
         *     context: Any context; the application context is used.
         */
        fun fromContext(context: Context): AlarmToolExecutor {
            return AlarmToolExecutor(AlarmClockScheduler(context.applicationContext))
        }
    }
}

/**
 * The on-device [AlarmScheduler] over the `AlarmClock` intents, which hand off to the user's
 * clock app without it having to be the default. `SKIP_UI` lets the clock schedule silently.
 * Not unit-tested (it needs a real clock app); the executor's logic is tested through the fake.
 */
private class AlarmClockScheduler(private val context: Context) : AlarmScheduler {
    override fun setTimer(
        durationSeconds: Int,
        label: String?,
    ) {
        val intent =
            Intent(AlarmClock.ACTION_SET_TIMER).apply {
                putExtra(AlarmClock.EXTRA_LENGTH, durationSeconds)
                putExtra(AlarmClock.EXTRA_SKIP_UI, true)
                label?.let { putExtra(AlarmClock.EXTRA_MESSAGE, it) }
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            }
        context.startActivity(intent)
    }

    override fun setAlarm(
        hour: Int,
        minute: Int,
        label: String?,
    ) {
        val intent =
            Intent(AlarmClock.ACTION_SET_ALARM).apply {
                putExtra(AlarmClock.EXTRA_HOUR, hour)
                putExtra(AlarmClock.EXTRA_MINUTES, minute)
                putExtra(AlarmClock.EXTRA_SKIP_UI, true)
                label?.let { putExtra(AlarmClock.EXTRA_MESSAGE, it) }
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            }
        context.startActivity(intent)
    }
}
