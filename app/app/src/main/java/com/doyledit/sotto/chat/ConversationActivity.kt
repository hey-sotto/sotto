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
    val local = ActivityItem.served(ActivityItem.OFFLINE_SERVED_LABEL)
    return copy(messages = messages.dropLast(1) + last.copy(servedOnDevice = true, activity = listOf(local)))
}

/**
 * Replaces the item with [item]'s id on the streaming turn (keeping its place), else appends it.
 * The `served` item stays last, so a live turn lists it where a reopened chat does: a new step
 * goes in before it, and a served item that arrives early remains the last item as steps follow.
 * This holds for a streaming turn that starts with an empty list, which is how one is created.
 */
internal fun ConversationUiState.upsertActivity(item: ActivityItem): ConversationUiState {
    val last = messages.lastOrNull()
    if (last == null || !last.isStreaming) return this
    val current = last.activity
    val at = current.indexOfFirst { it.id == item.id }
    val next =
        when {
            at >= 0 -> current.toMutableList().also { it[at] = item }
            item.id == ActivityItem.SERVED_ID -> current + item
            current.lastOrNull()?.id == ActivityItem.SERVED_ID -> current.dropLast(1) + item + current.last()
            else -> current + item
        }
    return copy(messages = messages.dropLast(1) + last.copy(activity = next))
}
