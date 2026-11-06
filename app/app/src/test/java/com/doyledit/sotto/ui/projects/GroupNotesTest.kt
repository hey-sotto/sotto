// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.projects

import androidx.compose.ui.unit.dp
import com.doyledit.sotto.projects.NoteInfo
import com.doyledit.sotto.projects.normalizedNote
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.ZoneOffset
import java.util.Locale

/**
 * The project screen's pure notes presenters: grouping by source chat (the same rules as the
 * Mac's `groupNotes`), the meter line, a group's heading words, the dot's offset, and the
 * note text limit the edit dialog enforces before anything is sent.
 */
class GroupNotesTest {
    private fun note(
        id: String,
        chatId: String?,
        createdAt: Double,
        title: String? = chatId?.let { "Chat $it" },
    ) = NoteInfo(id = id, chatId = chatId, chatTitle = title, content = "note $id", createdAt = createdAt)

    @Test
    fun groupsByChatNewestFirst() {
        val groups =
            groupNotes(
                listOf(
                    note("n1", "c1", 10.0),
                    note("n2", "c2", 30.0),
                    note("n3", "c1", 20.0),
                    note("n4", null, 5.0, title = null),
                    note("n5", "c2", 25.0),
                ),
            )

        // Groups by their newest note, newest first; the notes in each group newest first.
        assertEquals(listOf("c2", "c1", null), groups.map { it.chatId })
        assertEquals(listOf("n2", "n5"), groups[0].notes.map { it.id })
        assertEquals(listOf("n3", "n1"), groups[1].notes.map { it.id })
        assertEquals(NoteGroup("c2", "Chat c2", 2, 30.0, groups[0].notes), groups[0])
        assertEquals(20.0, groups[1].latest, 0.0)
        assertEquals(1, groups[2].count)
        assertNull(groups[2].chatTitle)
    }

    @Test
    fun tiesInsideAGroupFallBackToTheIdDescending() {
        val group = groupNotes(listOf(note("a", "c1", 10.0), note("c", "c1", 10.0), note("b", "c1", 10.0))).single()

        assertEquals(listOf("c", "b", "a"), group.notes.map { it.id })
    }

    @Test
    fun groupsWithTheSameLatestAreOrderedStably() {
        val first = groupNotes(listOf(note("n1", "c1", 10.0), note("n2", "c2", 10.0)))
        val second = groupNotes(listOf(note("n2", "c2", 10.0), note("n1", "c1", 10.0)))

        assertEquals(first.map { it.chatId }, second.map { it.chatId })
    }

    @Test
    fun theTitleIsTheFirstNoteThatCarriesOne() {
        val group = groupNotes(listOf(note("n1", "c1", 20.0, title = null), note("n2", "c1", 10.0, "Launch"))).single()

        assertEquals("Launch", group.chatTitle)
    }

    @Test
    fun noNotesMeansNoGroups() {
        assertTrue(groupNotes(emptyList()).isEmpty())
    }

    @Test
    fun theMeterReadsTheTokensUsedOfTheCap() {
        assertEquals("Notes use 41 of 600 tokens", notesMeter(tokensUsed = 41, tokenCap = 600))
        // A Mac that sends no cap reads as the documented 600.
        assertEquals("Notes use 0 of 600 tokens", notesMeter(tokensUsed = 0, tokenCap = 0))
    }

    @Test
    fun aGroupHeadingNamesItsChatCountAndDate() {
        val group = NoteGroup("c1", "Launch plan", 3, 1_762_041_600.0, emptyList())

        assertEquals("Launch plan", noteGroupTitle(group))
        assertEquals("3 notes, Nov 2, 2025", noteGroupSummary(group, ZoneOffset.UTC, Locale.US))
        assertEquals("1 note, Nov 2, 2025", noteGroupSummary(group.copy(count = 1), ZoneOffset.UTC, Locale.US))
    }

    @Test
    fun aGroupWithNoChatOrNoTitleHasAStandIn() {
        assertEquals("No source chat", noteGroupTitle(NoteGroup(null, null, 1, 0.0, emptyList())))
        assertEquals("Untitled chat", noteGroupTitle(NoteGroup("c1", "  ", 1, 0.0, emptyList())))
    }

    @Test
    fun theDotIsCenteredOnTheFirstLine() {
        assertEquals(7.dp, noteDotTopPadding(lineHeight = 20.dp, dotSize = 6.dp))
        // A dot taller than the line is never pushed above it.
        assertEquals(0.dp, noteDotTopPadding(lineHeight = 4.dp, dotSize = 6.dp))
    }

    @Test
    fun aNoteIsMeasuredTheWayTheMacStoresIt() {
        assertEquals("one two three", normalizedNote("  one\n two\t\tthree "))
        assertEquals(13, noteLength("  one\n two\t\tthree "))
        assertTrue(canSaveNote("x"))
        assertFalse(canSaveNote("   \n "))
        assertTrue(canSaveNote("a".repeat(NOTE_CONTENT_LIMIT)))
        assertFalse(canSaveNote("a".repeat(NOTE_CONTENT_LIMIT + 1)))
        // Code points, not UTF-16 units: an astral character counts once.
        assertEquals(1, noteLength(String(Character.toChars(0x1D11E))))
        assertEquals("12 of 500 characters", noteLengthLabel("twelve chars"))
    }
}
