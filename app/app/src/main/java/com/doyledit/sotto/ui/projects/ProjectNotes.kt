// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.projects

import com.doyledit.sotto.projects.NoteInfo
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.time.format.FormatStyle
import java.util.Locale

// The project screen's pure notes presenters (docs/specs/data-and-rest.md 3.5, 4.13 to 4.15):
// grouping by source chat, the meter, a group's heading, the dot's offset, and the note text
// rules the edit dialog checks before anything is sent. Pure, so they are unit-tested
// off-device, and the same rules as the Mac's Projects pane.

/** The size the notes block is held under when a Mac sends no cap (data-and-rest.md 4.13). */
const val NOTES_TOKEN_CAP: Int = 600

/** The most characters a note may hold (data-and-rest.md 4.14). */
const val NOTE_CONTENT_LIMIT: Int = 500

/**
 * A project's notes from one source chat, as the project screen lists them.
 *
 * @property chatId the source chat, or null for the notes with no source chat.
 * @property chatTitle the source chat's title, or null when it has none (or there is no chat).
 * @property count how many notes the group holds.
 * @property latest unix seconds of the group's newest note.
 * @property notes the group's notes, newest first.
 */
data class NoteGroup(
    val chatId: String?,
    val chatTitle: String?,
    val count: Int,
    val latest: Double,
    val notes: List<NoteInfo>,
)

/** Newest first, then the id descending, so the order is stable across reads. */
private val newestNoteFirst: Comparator<NoteInfo> =
    compareByDescending<NoteInfo> { it.createdAt }.thenByDescending { it.id }

/**
 * Groups notes by their source chat. Groups are ordered by their newest note, newest first, and
 * the notes in a group are newest first too; ties fall back to the id descending (a group's id
 * is its chat id, with the no-chat group last among equals), matching the Mac.
 *
 * Arguments:
 *     notes: The notes, in any order.
 *
 * Returns: One group per source chat.
 */
fun groupNotes(notes: List<NoteInfo>): List<NoteGroup> =
    notes
        .groupBy { it.chatId }
        .map { (chatId, members) ->
            val ordered = members.sortedWith(newestNoteFirst)
            NoteGroup(
                chatId = chatId,
                chatTitle = ordered.firstNotNullOfOrNull { it.chatTitle },
                count = ordered.size,
                latest = ordered.first().createdAt,
                notes = ordered,
            )
        }.sortedWith(compareByDescending<NoteGroup> { it.latest }.thenByDescending { it.chatId.orEmpty() })

/**
 * The meter line under the notes: how much of the notes block they use.
 *
 * Arguments:
 *     tokensUsed: The block's estimated size.
 *     tokenCap: The cap the Mac reports; zero (an older answer) reads as [NOTES_TOKEN_CAP].
 */
fun notesMeter(
    tokensUsed: Int,
    tokenCap: Int,
): String = "Notes use $tokensUsed of ${effectiveCap(tokenCap)} tokens"

/** The cap to show: the Mac's, or the documented one when it sent none. */
internal fun effectiveCap(tokenCap: Int): Int = tokenCap.takeIf { it > 0 } ?: NOTES_TOKEN_CAP

/**
 * A group's heading: its source chat's title, or a stand-in when there is no chat or no title.
 *
 * Arguments:
 *     group: The group.
 */
fun noteGroupTitle(group: NoteGroup): String =
    when {
        group.chatId == null -> "No source chat"
        group.chatTitle.isNullOrBlank() -> "Untitled chat"
        else -> group.chatTitle.trim()
    }

/**
 * A group's count and date, beside its heading: "3 notes, Nov 2, 2025".
 *
 * Arguments:
 *     group: The group.
 *     zone: The time zone the date is read in.
 *     locale: The locale the date is written in.
 */
fun noteGroupSummary(
    group: NoteGroup,
    zone: ZoneId = ZoneId.systemDefault(),
    locale: Locale = Locale.getDefault(),
): String {
    val count = if (group.count == 1) "1 note" else "${group.count} notes"
    val date =
        DateTimeFormatter
            .ofLocalizedDate(FormatStyle.MEDIUM)
            .withLocale(locale)
            .format(Instant.ofEpochMilli((group.latest * MILLIS_PER_SECOND).toLong()).atZone(zone))
    return "$count, $date"
}

private const val MILLIS_PER_SECOND = 1000

/**
 * A note as the Mac stores it: every whitespace run (newlines included) is one space, and the
 * ends are trimmed.
 *
 * Arguments:
 *     content: The text as typed.
 */
fun normalizedNote(content: String): String =
    buildString {
        var gap = false
        for (char in content) {
            if (char.isWhitespace()) {
                gap = isNotEmpty()
            } else {
                if (gap) append(' ')
                gap = false
                append(char)
            }
        }
    }

/**
 * A note's length the way the Mac counts it against [NOTE_CONTENT_LIMIT]: code points of the
 * stored text.
 *
 * Arguments:
 *     content: The text as typed.
 */
fun noteLength(content: String): Int = normalizedNote(content).let { it.codePointCount(0, it.length) }

/**
 * Whether a draft can be saved: not blank and within the limit.
 *
 * Arguments:
 *     content: The text as typed.
 */
fun canSaveNote(content: String): Boolean = noteLength(content) in 1..NOTE_CONTENT_LIMIT

/**
 * The draft's length against the limit, shown under the edit field.
 *
 * Arguments:
 *     content: The text as typed.
 */
fun noteLengthLabel(content: String): String = "${noteLength(content)} of $NOTE_CONTENT_LIMIT characters"

/**
 * Why a draft cannot be saved, or null when it can. A blank note is refused (to remove a note,
 * delete it), and so is one over the limit, which the Mac would answer with a 422.
 *
 * Arguments:
 *     content: The text as typed.
 */
fun noteDraftProblem(content: String): String? {
    val length = noteLength(content)
    return when {
        length == 0 -> "A note cannot be empty. To remove it, delete it."
        length > NOTE_CONTENT_LIMIT -> "A note can be at most $NOTE_CONTENT_LIMIT characters."
        else -> null
    }
}
