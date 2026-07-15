// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import android.Manifest
import android.content.ContentUris
import android.content.ContentValues
import android.content.Context
import android.content.pm.PackageManager
import android.provider.CalendarContract
import androidx.core.content.ContextCompat
import com.doyledit.sotto.tools.ToolArguments.string
import kotlinx.coroutines.CancellationException
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.add
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import java.time.Instant
import java.time.LocalDate
import java.time.LocalDateTime
import java.time.OffsetDateTime
import java.time.ZoneId

/** One calendar event read from or written to the device calendar (docs/specs/tools.md section 6). */
data class CalendarEvent(
    val title: String,
    val startMillis: Long,
    val endMillis: Long?,
    val location: String?,
)

/** The fields of a new event to create (docs/specs/tools.md section 6, `calendar_write`). */
data class NewCalendarEvent(
    val title: String,
    val startMillis: Long,
    val endMillis: Long?,
    val location: String?,
)

/**
 * Reads events from the device calendar over a time range (docs/specs/tools.md section 6,
 * `calendar_read`). The on-device implementation queries [CalendarContract]; unit tests supply a
 * fake so the executor's parsing and mapping run without a provider.
 */
fun interface CalendarReader {
    /** The events overlapping [[startMillis], [endMillis]); a null bound is open-ended. */
    fun read(
        startMillis: Long?,
        endMillis: Long?,
    ): List<CalendarEvent>
}

/**
 * Creates an event on the device calendar (docs/specs/tools.md section 6, `calendar_write`). The
 * on-device implementation inserts into [CalendarContract]; unit tests supply a fake.
 */
fun interface CalendarWriter {
    /**
     * Insert [event].
     *
     * Returns:
     *     The new event's id.
     */
    fun write(event: NewCalendarEvent): Long
}

/**
 * The on-device executor for `calendar_read` and `calendar_write` (docs/specs/tools.md section
 * 6). It routes on the tool `name`, gates each on its own runtime permission (`READ_CALENDAR`
 * for a read, `WRITE_CALENDAR` for a write), parses the ISO 8601 range or event fields, and
 * drives the reader or writer seam. It reports [ToolOutcome.Ok] on success,
 * [ToolOutcome.Unavailable] when the matching permission is not granted, and
 * [ToolOutcome.Failed] on a malformed argument, an unsupported tool, or a provider error.
 *
 * The permission check is defense in depth behind the handler's capability gate, so a stale
 * `caps.report` cannot turn a missing grant into a calendar read or write.
 *
 * Arguments:
 *     permissions: The runtime-permission source.
 *     reader: The calendar-read seam.
 *     writer: The calendar-write seam.
 */
class CalendarToolExecutor(
    private val permissions: RuntimePermissionState,
    private val reader: CalendarReader,
    private val writer: CalendarWriter,
) : DeviceToolExecutor {
    override suspend fun execute(
        tool: String,
        arguments: JsonElement,
    ): ToolOutcome {
        val obj = ToolArguments.asObject(arguments) ?: return ToolOutcome.Failed("bad_arguments", "expected an object")
        return when (tool) {
            "calendar_read" -> read(obj)
            "calendar_write" -> write(obj)
            else -> ToolOutcome.Failed("unsupported_tool", "calendar executor does not run '$tool'")
        }
    }

    private fun read(obj: JsonObject): ToolOutcome {
        val start = bound(obj.string("start"))
        val end = bound(obj.string("end"))
        return when {
            !permissions.isGranted(READ_CALENDAR_PERMISSION) -> ToolOutcome.Unavailable("permission_missing")
            start is Bound.Invalid -> badArgument("start")
            end is Bound.Invalid -> badArgument("end")
            else -> readRange((start as? Bound.At)?.millis, (end as? Bound.At)?.millis)
        }
    }

    private fun readRange(
        startMillis: Long?,
        endMillis: Long?,
    ): ToolOutcome =
        runCatching {
            val events = reader.read(startMillis, endMillis)
            ToolOutcome.Ok(
                buildJsonObject {
                    put("count", events.size)
                    put(
                        "events",
                        buildJsonArray {
                            events.forEach { event ->
                                add(
                                    buildJsonObject {
                                        put("title", event.title)
                                        put("start", isoOf(event.startMillis))
                                        event.endMillis?.let { put("end", isoOf(it)) }
                                        event.location?.let { put("location", it) }
                                    },
                                )
                            }
                        },
                    )
                },
            )
        }.getOrElse { mapFailure(it, "The calendar could not be read.") }

    private fun write(obj: JsonObject): ToolOutcome {
        val title = obj.string("title")
        val start = bound(obj.string("start"))
        val end = bound(obj.string("end"))
        return when {
            !permissions.isGranted(WRITE_CALENDAR_PERMISSION) -> ToolOutcome.Unavailable("permission_missing")
            title == null -> badArgument("title", missing = true)
            start is Bound.Absent -> badArgument("start", missing = true)
            start is Bound.Invalid -> badArgument("start")
            end is Bound.Invalid -> badArgument("end")
            else -> createEvent(title, (start as Bound.At).millis, (end as? Bound.At)?.millis, obj.string("location"))
        }
    }

    private fun createEvent(
        title: String,
        startMillis: Long,
        endMillis: Long?,
        location: String?,
    ): ToolOutcome =
        runCatching {
            val id = writer.write(NewCalendarEvent(title, startMillis, endMillis, location))
            ToolOutcome.Ok(
                buildJsonObject {
                    put("created", true)
                    put("event_id", id)
                },
            )
        }.getOrElse { mapFailure(it, "The event could not be created.") }

    /** An optional ISO 8601 bound argument: absent, present-but-unparseable, or a valid instant. */
    private sealed interface Bound {
        object Absent : Bound

        object Invalid : Bound

        data class At(val millis: Long) : Bound
    }

    private fun bound(raw: String?): Bound =
        when {
            raw == null -> Bound.Absent
            else -> parseIsoToMillis(raw)?.let(Bound::At) ?: Bound.Invalid
        }

    private fun badArgument(
        field: String,
        missing: Boolean = false,
    ): ToolOutcome {
        val prefix = if (missing) "missing '" else "unparseable '"
        return ToolOutcome.Failed("bad_arguments", "$prefix$field'")
    }

    private fun mapFailure(
        failure: Throwable,
        fallback: String,
    ): ToolOutcome {
        if (failure is CancellationException || failure !is Exception) throw failure
        return ToolOutcome.Failed("calendar_failed", failure.message ?: fallback)
    }

    companion object {
        /** The runtime permission `calendar_read` is backed by (docs/specs/tools.md section 6). */
        const val READ_CALENDAR_PERMISSION: String = Manifest.permission.READ_CALENDAR

        /** The runtime permission `calendar_write` is backed by (docs/specs/tools.md section 6). */
        const val WRITE_CALENDAR_PERMISSION: String = Manifest.permission.WRITE_CALENDAR

        /**
         * Parse an ISO 8601 instant, offset datetime, local datetime, or date into epoch millis
         * (docs/specs/tools.md section 6). A zoneless value is interpreted in the device's zone.
         * Returns null when nothing parses.
         */
        fun parseIsoToMillis(value: String): Long? =
            runCatching { Instant.parse(value).toEpochMilli() }.getOrNull()
                ?: runCatching { OffsetDateTime.parse(value).toInstant().toEpochMilli() }.getOrNull()
                ?: runCatching {
                    LocalDateTime.parse(value).atZone(ZoneId.systemDefault()).toInstant().toEpochMilli()
                }.getOrNull()
                ?: runCatching {
                    LocalDate.parse(value).atStartOfDay(ZoneId.systemDefault()).toInstant().toEpochMilli()
                }.getOrNull()

        private fun isoOf(millis: Long): String = Instant.ofEpochMilli(millis).toString()

        /**
         * Build the production executor from a [context], wiring the real permission check and the
         * [CalendarContract] provider. Registered under `calendar_read` and `calendar_write`.
         *
         * Arguments:
         *     context: Any context; the application context is retained.
         */
        fun fromContext(context: Context): CalendarToolExecutor {
            val app = context.applicationContext
            return CalendarToolExecutor(
                permissions = { permission ->
                    ContextCompat.checkSelfPermission(app, permission) == PackageManager.PERMISSION_GRANTED
                },
                reader = ProviderCalendarReader(app),
                writer = ProviderCalendarWriter(app),
            )
        }
    }
}

/**
 * The on-device [CalendarReader] over the [CalendarContract.Events] table. Not unit-tested (it
 * needs a real provider); the executor's logic is tested through the fake seam.
 */
private class ProviderCalendarReader(private val context: Context) : CalendarReader {
    override fun read(
        startMillis: Long?,
        endMillis: Long?,
    ): List<CalendarEvent> {
        val projection =
            arrayOf(
                CalendarContract.Events.TITLE,
                CalendarContract.Events.DTSTART,
                CalendarContract.Events.DTEND,
                CalendarContract.Events.EVENT_LOCATION,
            )
        val selection = StringBuilder()
        val args = mutableListOf<String>()
        startMillis?.let {
            selection.append(CalendarContract.Events.DTSTART).append(" >= ?")
            args.add(it.toString())
        }
        endMillis?.let {
            if (selection.isNotEmpty()) selection.append(" AND ")
            selection.append(CalendarContract.Events.DTSTART).append(" <= ?")
            args.add(it.toString())
        }
        val events = mutableListOf<CalendarEvent>()
        context.contentResolver.query(
            CalendarContract.Events.CONTENT_URI,
            projection,
            selection.toString().ifEmpty { null },
            args.toTypedArray().takeIf { it.isNotEmpty() },
            CalendarContract.Events.DTSTART + " ASC",
        )?.use { cursor ->
            while (cursor.moveToNext()) {
                events.add(
                    CalendarEvent(
                        title = cursor.getString(0) ?: "",
                        startMillis = cursor.getLong(1),
                        endMillis = if (cursor.isNull(2)) null else cursor.getLong(2),
                        location = cursor.getString(3),
                    ),
                )
            }
        }
        return events
    }
}

/**
 * The on-device [CalendarWriter] over [CalendarContract.Events]. Defaults a missing end to one
 * hour after the start. Not unit-tested (it needs a real provider); the executor is tested
 * through the fake seam.
 */
private class ProviderCalendarWriter(private val context: Context) : CalendarWriter {
    override fun write(event: NewCalendarEvent): Long {
        val values =
            ContentValues().apply {
                put(CalendarContract.Events.TITLE, event.title)
                put(CalendarContract.Events.DTSTART, event.startMillis)
                put(CalendarContract.Events.DTEND, event.endMillis ?: (event.startMillis + ONE_HOUR_MILLIS))
                event.location?.let { put(CalendarContract.Events.EVENT_LOCATION, it) }
                put(CalendarContract.Events.CALENDAR_ID, primaryCalendarId())
                put(CalendarContract.Events.EVENT_TIMEZONE, ZoneId.systemDefault().id)
            }
        val uri =
            context.contentResolver.insert(CalendarContract.Events.CONTENT_URI, values)
                ?: error("no calendar available to write to")
        return ContentUris.parseId(uri)
    }

    private fun primaryCalendarId(): Long {
        context.contentResolver.query(
            CalendarContract.Calendars.CONTENT_URI,
            arrayOf(CalendarContract.Calendars._ID),
            CalendarContract.Calendars.IS_PRIMARY + " = 1",
            null,
            null,
        )?.use { cursor -> if (cursor.moveToFirst()) return cursor.getLong(0) }
        return 1L
    }

    private companion object {
        const val ONE_HOUR_MILLIS = 60L * 60L * 1000L
    }
}
