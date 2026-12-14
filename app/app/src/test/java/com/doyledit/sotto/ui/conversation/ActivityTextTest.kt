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
        assertEquals("", headerLine(emptyList(), live = false))
        assertNull(servedLine(emptyList()))
        assertEquals(0, failedCount(emptyList()))
        assertFalse(hasHeader(emptyList(), live = false))
        assertTrue(hasHeader(listOf(served), live = false))
    }

    @Test
    fun aSettledTurnWithAnyItemKeepsItsHeader() {
        assertTrue(hasHeader(listOf(served), live = false))
        assertTrue(hasHeader(listOf(search, served), live = false))
    }

    @Test
    fun aStreamingTurnShowsALiveWorkingHeaderBeforeAnyStep() {
        assertTrue(hasHeader(emptyList(), live = true))
        assertEquals("Working...", headerLine(emptyList(), live = true))
        assertEquals("Working...", headerLine(listOf(served), live = true))
    }

    @Test
    fun theFirstStepReplacesTheWorkingLine() {
        assertEquals(search.label, headerLine(listOf(served, search), live = true))
        assertEquals("Working...", headerLine(listOf(served), live = true))
    }

    @Test
    fun aSettledPlainTurnShowsTheServedLineNotWorking() {
        assertEquals("", headerLine(listOf(served), live = false))
        assertEquals(served.label, servedLine(listOf(served)))
        assertTrue(hasHeader(listOf(served), live = false))
    }

    @Test
    fun aFailedTurnWithNoStepSettlesToADidNotFinishLine() {
        assertTrue(hasHeader(emptyList(), live = false, failed = true))
        assertEquals("Did not finish", displayLine(emptyList(), live = false, failed = true))
        assertEquals("", displayLine(emptyList(), live = false, failed = false))
    }

    @Test
    fun aFailedTurnKeepsItsStepsButTheFailedLineBeatsAServedLine() {
        assertEquals("Searched the web", displayLine(listOf(search), live = false, failed = true))
        assertEquals("Did not finish", displayLine(listOf(served), live = false, failed = true))
        assertEquals(served.label, displayLine(listOf(served), live = false, failed = false))
        assertEquals("Working...", displayLine(emptyList(), live = true, failed = false))
    }

    @Test
    fun servedItemHasNoElapsedButContextItemsKeepIt() {
        val servedTimed = served.copy(startedAt = 5.0, endedAt = 5.0)
        assertNull(elapsedText(servedTimed))
        assertNull(elapsedText(servedTimed.copy(kind = ActivityKind.Tool)))
        assertNull(elapsedText(servedTimed.copy(id = "other")))
        assertEquals("0.0s", elapsedText(notes.copy(startedAt = 5.0, endedAt = 5.0)))
    }

    private fun think(n: Int): ActivityItem {
        val base = item("think_$n", "Thought for ${n}s", kind = ActivityKind.Thinking)
        return base.copy(startedAt = 1.0, endedAt = 8.8)
    }

    private fun web(
        n: Int,
        state: ActivityState = ActivityState.Done,
    ) = item("tool_${n}_0", "Searched the web for q$n", state).copy(tool = "web_search")

    @Test
    fun liveTurnHidesTheServedRow() {
        val items = listOf(served)
        assertEquals(emptyList<ActivityItem>(), visibleRows(items, live = true))
        assertFalse(hasStep(items))
        assertTrue(hasHeader(listOf(search, served), live = true))
        assertTrue(hasStep(listOf(served, search)))
    }

    @Test
    fun settledTurnShowsTheServedRowLast() {
        assertEquals(listOf(search, notes, served), visibleRows(listOf(served, search, notes), live = false))
        assertEquals(listOf(search), visibleRows(listOf(served, search), live = true))
    }

    @Test
    fun thinkingRowsShowTheirTimeOnlyInTheLabel() {
        assertNull(elapsedText(think(1)))
        assertEquals("7.8s", elapsedText(web(1).copy(startedAt = 1.0, endedAt = 8.8)))
    }

    @Test
    fun settledHeaderGroupsRepeatedStepsByKindAndTool() {
        val items = (1..6).map { think(it) } + (1..9).map { web(it) }
        assertEquals("Thought 6 times, searched the web 9 times", headerLine(items, live = false))
    }

    @Test
    fun settledHeaderKeepsFirstSeenOrderAndSingleLabels() {
        val items = listOf(notes, web(1), think(1), web(2))
        assertEquals(
            "Used project notes, searched the web 2 times, thought for 1s",
            headerLine(items, live = false),
        )
    }

    @Test
    fun repeatedOtherToolsAreNamedByTheirTool() {
        val timer = item("tool_1_0", "Set a timer").copy(tool = "set_timer")
        val items = listOf(timer, timer.copy(id = "tool_2_0"))
        assertEquals("Used set timer 2 times", headerLine(items, live = false))
    }

    @Test
    fun failedStepsStillCountedInTheSuffixWhenGrouped() {
        val items = (1..3).map { web(it, if (it > 1) ActivityState.Failed else ActivityState.Done) }
        assertEquals("Searched the web 3 times", headerLine(items, live = false))
        assertEquals("2 failed", settledSuffix(items))
    }

    private fun assertGlyph(
        expected: HeaderGlyph,
        items: List<ActivityItem>,
        live: Boolean,
        failed: Boolean,
    ) = assertEquals(expected, headerIconFor(items, live, failed))

    @Test
    fun headerIconIsNeutralWorkingBeforeAnyStep() {
        assertGlyph(HeaderGlyph(ActivityIcon.Working), emptyList(), live = true, failed = false)
        assertGlyph(HeaderGlyph(ActivityIcon.Working), listOf(served), live = true, failed = false)
    }

    @Test
    fun liveHeaderIconIsTheIconOfTheStepItNames() {
        val running = item("tool_1_0", "Searching the web", ActivityState.Running)
        assertGlyph(HeaderGlyph(ActivityIcon.Tool), listOf(notes, running), live = true, failed = false)
        assertGlyph(HeaderGlyph(ActivityIcon.Context), listOf(running, notes), live = true, failed = false)
        val thinking = item("think_0", "Thinking", ActivityState.Running, ActivityKind.Thinking)
        assertGlyph(HeaderGlyph(ActivityIcon.Thinking), listOf(thinking), live = true, failed = false)
    }

    @Test
    fun settledHeaderIconIsTheFirstGroupsIcon() {
        val thinking = item("think_0", "Thought for 2s", kind = ActivityKind.Thinking)
        assertGlyph(HeaderGlyph(ActivityIcon.Tool), listOf(search, thinking, notes), live = false, failed = false)
        assertGlyph(HeaderGlyph(ActivityIcon.Thinking), listOf(thinking, search, served), live = false, failed = false)
    }

    @Test
    fun settledHeaderWithOnlyTheServedLineWearsTheServedCheck() {
        assertGlyph(HeaderGlyph(ActivityIcon.Served), listOf(served), live = false, failed = false)
    }

    @Test
    fun didNotFinishWearsTheFailedStyle() {
        assertGlyph(HeaderGlyph(ActivityIcon.Neutral, failed = true), emptyList(), live = false, failed = true)
        assertGlyph(HeaderGlyph(ActivityIcon.Neutral, failed = true), listOf(served), live = false, failed = true)
    }

    @Test
    fun aSkippedFirstStepKeepsTheRingIcon() {
        val declined = item("tool_1_0", "Didn't send a text", ActivityState.Skipped)
        assertGlyph(HeaderGlyph(ActivityIcon.Neutral), listOf(declined), live = false, failed = false)
    }
}
