// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import com.doyledit.sotto.chat.ActivityItem
import com.doyledit.sotto.chat.ActivityKind
import com.doyledit.sotto.chat.ActivityState
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ActivityTextTest {
    private fun item(
        id: String,
        label: String,
        state: ActivityState = ActivityState.Done,
        kind: ActivityKind = ActivityKind.Tool,
    ) = ActivityItem(id, kind, state, label)

    private fun timed(
        startedAt: Double?,
        endedAt: Double?,
    ) = item("a", "A").copy(startedAt = startedAt, endedAt = endedAt)

    private val notes = item("ctx_notes", "Used project notes", kind = ActivityKind.Context)
    private val search = item("tool_1_0", "Searched the web")
    private val served = ActivityItem.served("Answered by test-model:1b on your Mac")

    @Test
    fun liveHeaderNamesTheLatestStepInPresentTense() {
        val running = item("tool_1_0", "Searching the web", ActivityState.Running)
        assertEquals("Searching the web", headerLine(listOf(notes, running, served), live = true))
    }

    @Test
    fun settledHeaderIsPastTenseJoinedByCommas() {
        assertEquals("Searched the web, used project notes", headerLine(listOf(search, notes), live = false))
    }

    @Test
    fun settledHeaderExcludesTheServedItemAndServedLineShowsIt() {
        val items = listOf(search, served)
        assertEquals("Searched the web", headerLine(items, live = false))
        assertEquals("Answered by test-model:1b on your Mac", servedLine(items))
        assertNull(servedLine(listOf(search)))
    }

    @Test
    fun oneFailedStepAddsOneFailedSuffix() {
        val failed = item("tool_1_1", "Set a timer", ActivityState.Failed)
        assertEquals(1, failedCount(listOf(search, failed)))
        assertEquals("1 failed", settledSuffix(listOf(search, failed)))
        assertNull(settledSuffix(listOf(search)))
    }

    @Test
    fun skippedRowShowsDeclinedSummaryAndIsNotCounted() {
        val skipped = item("tool_1_0", "Sent a text", ActivityState.Skipped).copy(summary = "Declined")
        val unknown = item("x", "Odd", ActivityState.Unknown, ActivityKind.Unknown)
        assertEquals(0, failedCount(listOf(skipped, unknown)))
        assertNull(settledSuffix(listOf(skipped, unknown)))
        assertEquals("Declined", skipped.summary)
    }

    @Test
    fun skippedUsesTheNeutralIcon() {
        val skipped = item("tool_1_0", "Sent a text", ActivityState.Skipped)
        assertEquals(ActivityIcon.Neutral, iconFor(skipped))
        assertEquals(ActivityIcon.Tool, iconFor(search))
        assertEquals(ActivityIcon.Context, iconFor(notes))
        assertEquals(ActivityIcon.Thinking, iconFor(item("think_1", "Thought", kind = ActivityKind.Thinking)))
        assertEquals(ActivityIcon.Served, iconFor(served))
        assertEquals(ActivityIcon.Neutral, iconFor(item("x", "Odd", ActivityState.Unknown, ActivityKind.Unknown)))
    }

    @Test
    fun fiftyItemsStillGiveAOneLineHeaderUnder80Chars() {
        val many = (1..50).map { item("tool_$it", "Searched the web for item $it") }
        val line = headerLine(many, live = false)
        assertTrue(line.length <= 80)
        assertTrue(line.endsWith("…"))
        assertFalse(line.contains('\n'))
    }

    @Test
    fun elapsedTextFormatsOneDecimal() {
        assertEquals("1.8s", elapsedText(timed(10.0, 11.84)))
        assertEquals("0.0s", elapsedText(timed(10.0, 10.0)))
        assertNull(elapsedText(timed(10.0, null)))
        assertNull(elapsedText(timed(10.0, 9.0)))
    }

    @Test
    fun urlsInFindsHttpAndHttpsLinks() {
        val detail = "One (https://a.example/x?y=1). Two http://b.example/z, ftp://c.example and mailto:d@e.example"
        val found = urlsIn(detail).map { detail.substring(it) }
        assertEquals(listOf("https://a.example/x?y=1", "http://b.example/z"), found)
    }

    @Test
    fun noItemsMeansNoHeader() {
        assertEquals("", headerLine(emptyList(), live = true))
        assertEquals("", headerLine(emptyList(), live = false))
        assertNull(servedLine(emptyList()))
        assertEquals(0, failedCount(emptyList()))
        assertFalse(hasHeader(emptyList(), servedOnDevice = false))
        assertTrue(hasHeader(listOf(served), servedOnDevice = false))
    }

    @Test
    fun servedOnlyHeaderIsHiddenWhenTheOnDeviceLabelAlreadySaysIt() {
        assertTrue(hasHeader(listOf(served), servedOnDevice = false))
        assertFalse(hasHeader(listOf(served), servedOnDevice = true))
        assertTrue(hasHeader(listOf(search, served), servedOnDevice = true))
    }

    @Test
    fun servedItemHasNoElapsedButContextItemsKeepIt() {
        val servedTimed = served.copy(startedAt = 5.0, endedAt = 5.0)
        assertNull(elapsedText(servedTimed))
        assertNull(elapsedText(servedTimed.copy(kind = ActivityKind.Tool)))
        assertNull(elapsedText(servedTimed.copy(id = "other")))
        assertEquals("0.0s", elapsedText(notes.copy(startedAt = 5.0, endedAt = 5.0)))
    }
}
