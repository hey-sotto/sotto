// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import com.doyledit.sotto.chat.ActivityItem
import com.doyledit.sotto.chat.ActivityKind
import com.doyledit.sotto.chat.ActivityState
import java.util.Locale

/*
 * Pure text and icon decisions for the activity header (docs/superpowers/specs/
 * 2026-12-12-agent-activity-design.md, "Phone UI"). The Mac writes each label in present tense
 * while the step runs and in past tense once it settles, so the header never rewrites tense; it
 * only chooses which labels to show. Labels, summaries and details are never logged.
 */

/** The longest the collapsed header line may be, ellipsis included. */
private const val MAX_HEADER_CHARS = 80

private const val ELLIPSIS = "…"

/** The live line before the first step arrives, in the same three-dot style as the Mac's labels. */
internal const val WORKING_LINE = "Working..."

/** The settled line of a turn that ended in an error and has no step or served line to show. */
internal const val FAILED_LINE = "Did not finish"

/** Which glyph a row wears. [Neutral] covers a declined step and any kind or state this build does not know;
 * [Working] is the header's own glyph before the first step arrives. */
internal enum class ActivityIcon { Tool, Context, Thinking, Served, Neutral, Working }

private fun ActivityItem.isServed() = kind == ActivityKind.Served || id == ActivityItem.SERVED_ID

/** True when the turn has a step the header can name: anything but the served item. */
internal fun hasStep(items: List<ActivityItem>): Boolean = items.any { !it.isServed() }

/**
 * True when there is anything to draw above the reply. A live turn always has one, so the header
 * holds its slot from the first frame and later updates never move the reply. Settled, a lone
 * served item still gets a header (a phone-answered reply states its reason there), and so does
 * a [failed] turn, so settling never removes a line and shifts text already shown.
 */
internal fun hasHeader(
    items: List<ActivityItem>,
    live: Boolean,
    failed: Boolean = false,
): Boolean = live || failed || items.isNotEmpty()

/**
 * The rows the expanded list shows: every step in first-seen order, then the served row last.
 * A live turn has no served row yet.
 */
internal fun visibleRows(
    items: List<ActivityItem>,
    live: Boolean,
): List<ActivityItem> {
    val steps = items.filterNot { it.isServed() }
    return if (live) steps else steps + items.filter { it.isServed() }
}

/**
 * The single collapsed line.
 *
 * While [live] it is the label of the latest step that is not the served item (present tense
 * while that step runs), or "Working..." until the first step arrives. Settled, it summarizes the
 * steps in past tense: grouped by kind (and tool) in first-seen order, a group that repeats
 * reading "Searched the web 9 times" and a lone step keeping its own label (see [groupPhrase]).
 * The served item is excluded (see [servedLine]). Later phrases start lower case so the line
 * reads as one sentence. The result is clipped to 80 characters with an ellipsis and never has a
 * newline.
 *
 * @return the line. A live turn with no step yet reads [WORKING_LINE]; a settled one with no step
 *     is empty (the caller falls back to [servedLine]).
 */
internal fun headerLine(
    items: List<ActivityItem>,
    live: Boolean,
): String {
    val steps = items.filterNot { it.isServed() }
    val line =
        if (live) {
            steps.lastOrNull()?.label?.replace('\n', ' ')?.trim().orEmpty()
                .ifEmpty { WORKING_LINE }
        } else {
            groupedPhrases(steps)
                .mapIndexed { index, phrase -> if (index == 0) phrase else phrase.decapitalised() }
                .joinToString(", ")
        }
    return line.clipped()
}

private fun String.decapitalised(): String =
    if (length > 1 && this[0].isUpperCase() && this[1].isLowerCase()) {
        this[0].lowercaseChar() + substring(1)
    } else {
        this
    }

private fun String.clipped(): String {
    if (length <= MAX_HEADER_CHARS) return this
    return take(MAX_HEADER_CHARS - 1).trimEnd() + ELLIPSIS
}

/** The served item's label ("Answered by <model> on your Mac"), or null when there is none. */
internal fun servedLine(items: List<ActivityItem>): String? = items.lastOrNull { it.isServed() }?.label

/**
 * How long a step took, one decimal (`"1.8s"`), or null while it runs, when a time is missing,
 * or for the served item (it has no duration). A thinking row carries its time in its label
 * ("Thought for 7s"), so it gets none here and the time is never shown twice.
 */
internal fun elapsedText(item: ActivityItem): String? {
    if (item.isServed() || item.kind == ActivityKind.Thinking) return null
    val start = item.startedAt
    val end = item.endedAt
    val seconds = if (start == null || end == null) null else end - start
    return seconds?.takeIf { it >= 0.0 }?.let { String.format(Locale.ROOT, "%.1fs", it) }
}

/** The icon for a row. A skipped step is neutral, as is any kind this build does not know. */
internal fun iconFor(item: ActivityItem): ActivityIcon =
    if (item.state == ActivityState.Skipped) {
        ActivityIcon.Neutral
    } else {
        when (item.kind) {
            ActivityKind.Tool -> ActivityIcon.Tool
            ActivityKind.Context -> ActivityIcon.Context
            ActivityKind.Thinking -> ActivityIcon.Thinking
            ActivityKind.Served -> ActivityIcon.Served
            ActivityKind.Unknown -> ActivityIcon.Neutral
        }
    }
