// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

/**
 * The phone answered, so whatever the Mac did before it failed is not what produced this reply:
 * the activity list becomes just the local served item.
 */
internal fun ConversationUiState.markStreamingTurnLocal(): ConversationUiState {
    val last = messages.lastOrNull()
    if (last == null || !last.isStreaming) return this
    val local = ActivityItem.served(ActivityItem.LOCAL_SERVED_LABEL)
    return copy(messages = messages.dropLast(1) + last.copy(servedOnDevice = true, activity = listOf(local)))
}

/** Replaces the item with [item]'s id on the streaming turn (keeping its place), else appends it. */
internal fun ConversationUiState.upsertActivity(item: ActivityItem): ConversationUiState {
    val last = messages.lastOrNull()
    if (last == null || !last.isStreaming) return this
    val at = last.activity.indexOfFirst { it.id == item.id }
    val next = if (at < 0) last.activity + item else last.activity.toMutableList().also { it[at] = item }
    return copy(messages = messages.dropLast(1) + last.copy(activity = next))
}
