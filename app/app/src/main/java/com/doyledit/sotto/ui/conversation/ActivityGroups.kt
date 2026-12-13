// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import com.doyledit.sotto.chat.ActivityItem
import com.doyledit.sotto.chat.ActivityKind
import com.doyledit.sotto.chat.ActivityState

/** One phrase per group of like steps, in first-seen order (see [headerLine]). */
internal fun groupedPhrases(steps: List<ActivityItem>): List<String> {
    val groups = steps.groupBy { groupKey(it) }
    return groups.values.map { groupPhrase(it) }
}

/** Steps that did the same thing share a key: kind, plus the tool for a tool call. */
private fun groupKey(item: ActivityItem): String =
    when (item.kind) {
        ActivityKind.Thinking -> "thinking"
        ActivityKind.Tool -> "tool:" + (item.tool ?: item.id)
        else -> "${item.kind}:${item.id}"
    }

private fun groupPhrase(group: List<ActivityItem>): String {
    val first = group.first()
    if (group.size == 1) return first.label.replace('\n', ' ').trim()
    val times = "${group.size} times"
    return when {
        first.kind == ActivityKind.Thinking -> "Thought $times"
        first.tool == "web_search" -> "Searched the web $times"
        first.kind == ActivityKind.Tool -> "Used ${first.tool.orEmpty().replace('_', ' ')} $times"
        else -> "${first.label.replace('\n', ' ').trim()} $times"
    }
}

/** How many steps failed. A declined ([ActivityState.Skipped]) or unknown step is not a failure. */
internal fun failedCount(items: List<ActivityItem>): Int {
    return items.count { it.state == ActivityState.Failed }
}

/** The quiet suffix for a settled header, `"1 failed"`, or null when nothing failed. */
internal fun settledSuffix(items: List<ActivityItem>): String? {
    return failedCount(items).takeIf { it > 0 }?.let { "$it failed" }
}
