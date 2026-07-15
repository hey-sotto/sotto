// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.put
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Unit tests for [AlarmToolExecutor] (docs/specs/tools.md section 6, `set_timer`, `set_alarm`).
 * They drive the executor against a fake [AlarmScheduler] seam and exercise the `time` parser,
 * covering the timer happy path, the minimum-duration rule, the two alarm time formats, an
 * unparseable time, and an unsupported tool `name`.
 */
class AlarmToolExecutorTest {
    private class FakeScheduler : AlarmScheduler {
        val timers = mutableListOf<Pair<Int, String?>>()
        val alarms = mutableListOf<Triple<Int, Int, String?>>()

        override fun setTimer(
            durationSeconds: Int,
            label: String?,
        ) {
            timers.add(durationSeconds to label)
        }

        override fun setAlarm(
            hour: Int,
            minute: Int,
            label: String?,
        ) {
            alarms.add(Triple(hour, minute, label))
        }
    }

    @Test
    fun setTimerSchedulesAndReturnsOk() =
        runBlocking {
            val scheduler = FakeScheduler()
            val outcome =
                AlarmToolExecutor(scheduler).execute(
                    "set_timer",
                    buildJsonObject {
                        put("duration_seconds", 300)
                        put("label", "tea")
                    },
                )

            assertTrue(outcome is ToolOutcome.Ok)
            assertEquals(listOf(300 to "tea"), scheduler.timers)
        }

    @Test
    fun setTimerBelowMinimumIsBadArguments() =
        runBlocking {
            val scheduler = FakeScheduler()
            val outcome =
                AlarmToolExecutor(scheduler).execute("set_timer", buildJsonObject { put("duration_seconds", 0) })

            assertEquals("bad_arguments", (outcome as ToolOutcome.Failed).code)
            assertTrue(scheduler.timers.isEmpty())
        }

    @Test
    fun setTimerWithoutDurationIsBadArguments() =
        runBlocking {
            val outcome = AlarmToolExecutor(FakeScheduler()).execute("set_timer", buildJsonObject { })

            assertEquals("bad_arguments", (outcome as ToolOutcome.Failed).code)
        }

    @Test
    fun setAlarmParsesClockTime() =
        runBlocking {
            val scheduler = FakeScheduler()
            val outcome = AlarmToolExecutor(scheduler).execute("set_alarm", buildJsonObject { put("time", "07:05") })

            assertTrue(outcome is ToolOutcome.Ok)
            assertEquals(listOf(Triple(7, 5, null)), scheduler.alarms)
            val time = (outcome as ToolOutcome.Ok).output.jsonObject["time"] as JsonPrimitive
            assertEquals("07:05", time.contentOrNull)
        }

    @Test
    fun setAlarmParsesIsoDatetime() =
        runBlocking {
            val scheduler = FakeScheduler()
            val outcome =
                AlarmToolExecutor(scheduler).execute(
                    "set_alarm",
                    buildJsonObject {
                        put("time", "2026-07-14T09:30:00")
                        put("label", "standup")
                    },
                )

            assertTrue(outcome is ToolOutcome.Ok)
            assertEquals(listOf(Triple(9, 30, "standup")), scheduler.alarms)
        }

    @Test
    fun setAlarmWithUnparseableTimeIsBadArguments() =
        runBlocking {
            val scheduler = FakeScheduler()
            val outcome =
                AlarmToolExecutor(scheduler).execute("set_alarm", buildJsonObject { put("time", "half past nine") })

            assertEquals("bad_arguments", (outcome as ToolOutcome.Failed).code)
            assertTrue("an unparseable time never schedules", scheduler.alarms.isEmpty())
        }

    @Test
    fun unsupportedToolIsFailed() =
        runBlocking {
            val outcome = AlarmToolExecutor(FakeScheduler()).execute("get_battery", buildJsonObject { })

            assertEquals("unsupported_tool", (outcome as ToolOutcome.Failed).code)
        }

    @Test
    fun parseAlarmTimeRejectsGarbage() {
        assertNull(AlarmToolExecutor.parseAlarmTime("nope"))
        assertEquals(AlarmTime(23, 59), AlarmToolExecutor.parseAlarmTime("23:59"))
    }
}
