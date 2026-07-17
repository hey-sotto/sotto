// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.intOrNull
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.longOrNull
import kotlinx.serialization.json.put
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.Instant

/**
 * Unit tests for [CalendarToolExecutor] (docs/specs/tools.md section 6, `calendar_read`,
 * `calendar_write`). They drive the executor against fake permission, reader, and writer seams,
 * covering the per-tool permission gate, the ISO-range read, the create happy path, an
 * unparseable date, a missing required field, and an unsupported tool `name`.
 */
class CalendarToolExecutorTest {
    private class FakeReader(val events: List<CalendarEvent> = emptyList()) : CalendarReader {
        val ranges = mutableListOf<Pair<Long?, Long?>>()

        override fun read(
            startMillis: Long?,
            endMillis: Long?,
        ): List<CalendarEvent> {
            ranges.add(startMillis to endMillis)
            return events
        }
    }

    private class FakeWriter(val id: Long = 99L) : CalendarWriter {
        val written = mutableListOf<NewCalendarEvent>()

        override fun write(event: NewCalendarEvent): Long {
            written.add(event)
            return id
        }
    }

    private fun executor(
        granted: Set<String> =
            setOf(CalendarToolExecutor.READ_CALENDAR_PERMISSION, CalendarToolExecutor.WRITE_CALENDAR_PERMISSION),
        reader: CalendarReader = FakeReader(),
        writer: CalendarWriter = FakeWriter(),
    ): CalendarToolExecutor =
        CalendarToolExecutor(
            permissions = { it in granted },
            reader = reader,
            writer = writer,
        )

    @Test
    fun readWithoutPermissionIsUnavailable() =
        runBlocking {
            val reader = FakeReader()
            val outcome = executor(granted = emptySet(), reader = reader).execute("calendar_read", buildJsonObject { })

            assertEquals("permission_missing", (outcome as ToolOutcome.Unavailable).code)
            assertTrue("a missing permission never queries the provider", reader.ranges.isEmpty())
        }

    @Test
    fun readReturnsEventsWithinRange() =
        runBlocking {
            val start = Instant.parse("2026-07-14T00:00:00Z").toEpochMilli()
            val end = Instant.parse("2026-07-15T00:00:00Z").toEpochMilli()
            val reader = FakeReader(listOf(CalendarEvent("Standup", start, end, "Room 1")))
            val outcome =
                executor(reader = reader).execute(
                    "calendar_read",
                    buildJsonObject {
                        put("start", "2026-07-14T00:00:00Z")
                        put("end", "2026-07-15T00:00:00Z")
                    },
                )

            val output = (outcome as ToolOutcome.Ok).output.jsonObject
            assertEquals(1, (output["count"] as JsonPrimitive).intOrNull)
            assertEquals(listOf(start to end), reader.ranges)
            val event = output["events"]!!.jsonArray[0].jsonObject
            assertEquals("Standup", (event["title"] as JsonPrimitive).contentOrNull)
            assertEquals("Room 1", (event["location"] as JsonPrimitive).contentOrNull)
        }

    @Test
    fun writeWithoutPermissionIsUnavailable() =
        runBlocking {
            val writer = FakeWriter()
            val outcome =
                executor(granted = emptySet(), writer = writer).execute(
                    "calendar_write",
                    buildJsonObject {
                        put("title", "Lunch")
                        put("start", "2026-07-14T12:00:00Z")
                    },
                )

            assertEquals("permission_missing", (outcome as ToolOutcome.Unavailable).code)
            assertTrue(writer.written.isEmpty())
        }

    @Test
    fun writeCreatesEventAndReturnsId() =
        runBlocking {
            val writer = FakeWriter(id = 7L)
            val outcome =
                executor(writer = writer).execute(
                    "calendar_write",
                    buildJsonObject {
                        put("title", "Lunch")
                        put("start", "2026-07-14T12:00:00Z")
                        put("location", "Cafe")
                    },
                )

            val output = (outcome as ToolOutcome.Ok).output.jsonObject
            assertEquals(7L, (output["event_id"] as JsonPrimitive).longOrNull)
            val event = writer.written.single()
            assertEquals("Lunch", event.title)
            assertEquals(Instant.parse("2026-07-14T12:00:00Z").toEpochMilli(), event.startMillis)
            assertNull("a missing end stays null for the seam to default", event.endMillis)
            assertEquals("Cafe", event.location)
        }

    @Test
    fun writeWithoutTitleIsBadArguments() =
        runBlocking {
            val outcome = executor().execute("calendar_write", buildJsonObject { put("start", "2026-07-14T12:00:00Z") })

            assertEquals("bad_arguments", (outcome as ToolOutcome.Failed).code)
        }

    @Test
    fun writeWithUnparseableStartIsBadArguments() =
        runBlocking {
            val writer = FakeWriter()
            val outcome =
                executor(writer = writer).execute(
                    "calendar_write",
                    buildJsonObject {
                        put("title", "Lunch")
                        put("start", "soon")
                    },
                )

            assertEquals("bad_arguments", (outcome as ToolOutcome.Failed).code)
            assertTrue(writer.written.isEmpty())
        }

    @Test
    fun unsupportedToolIsFailed() =
        runBlocking {
            val outcome = executor().execute("get_battery", buildJsonObject { })

            assertEquals("unsupported_tool", (outcome as ToolOutcome.Failed).code)
        }

    @Test
    fun parseIsoToMillisHandlesInstantAndRejectsGarbage() {
        val expected = Instant.parse("2026-07-14T12:00:00Z").toEpochMilli()
        assertEquals(expected, CalendarToolExecutor.parseIsoToMillis("2026-07-14T12:00:00Z"))
        assertNull(CalendarToolExecutor.parseIsoToMillis("not a date"))
    }
}
