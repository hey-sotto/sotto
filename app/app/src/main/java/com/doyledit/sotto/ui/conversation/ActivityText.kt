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

/** Which glyph a row wears. [Neutral] covers a declined step and any kind or state this build does not know. */
internal enum class ActivityIcon { Tool, Context, Thinking, Served, Neutral }

private fun ActivityItem.isServed() = kind == ActivityKind.Served || id == ActivityItem.SERVED_ID

/**
 * True when there is anything to draw above the reply. A lone served item still gets a header
 * ("Answered on the phone"), except on a reply marked [servedOnDevice], where the on-device
 * label already says it and a second near-identical line would repeat it.
 */
internal fun hasHeader(
    items: List<ActivityItem>,
    servedOnDevice: Boolean,
): Boolean = if (servedOnDevice) items.any { !it.isServed() } else items.isNotEmpty()

/**
 * The single collapsed line.
 *
 * While [live] it is the label of the latest step that is not the served item (present tense
 * while that step runs). Settled, it is every step's past-tense label joined by commas, the
 * served item excluded (see [servedLine]). Later labels start lower case so the line reads as
 * one sentence. The result is clipped to 80 characters with an ellipsis and never has a newline.
 *
 * @return the line, or an empty string when there is no step to name.
 */
internal fun headerLine(
    items: List<ActivityItem>,
    live: Boolean,
): String {
    val steps = items.filterNot { it.isServed() }.map { it.label.replace('\n', ' ').trim() }
    val line =
        if (live) {
            steps.lastOrNull().orEmpty()
        } else {
            steps.mapIndexed { index, label -> if (index == 0) label else label.decapitalised() }.joinToString(", ")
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

/** How many steps failed. A declined ([ActivityState.Skipped]) or unknown step is not a failure. */
internal fun failedCount(items: List<ActivityItem>): Int {
    return items.count { it.state == ActivityState.Failed }
}

/** The quiet suffix for a settled header, `"1 failed"`, or null when nothing failed. */
internal fun settledSuffix(items: List<ActivityItem>): String? {
    return failedCount(items).takeIf { it > 0 }?.let { "$it failed" }
}

/** The served item's label ("Answered by <model> on your Mac"), or null when there is none. */
internal fun servedLine(items: List<ActivityItem>): String? = items.lastOrNull { it.isServed() }?.label

/**
 * How long a step took, one decimal (`"1.8s"`), or null while it runs, when a time is missing,
 * or for the served item (it has no duration).
 */
internal fun elapsedText(item: ActivityItem): String? {
    if (item.isServed()) return null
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
