// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

/** What an [ActivityItem] describes. A kind this build does not know decodes to [Unknown]. */
enum class ActivityKind { Tool, Context, Thinking, Served, Unknown }

/** Where an [ActivityItem] is in its life. A state this build does not know decodes to [Unknown]. */
enum class ActivityState { Running, Done, Failed, Skipped, Unknown }

/**
 * One line of a turn's agent activity: a tool call, a context source, reasoning, or where the
 * turn was answered. Items are keyed by [id]; a later item with the same id replaces the earlier.
 *
 * Timestamps are epoch seconds. [label], [summary] and [detail] are plain text the Mac has
 * already clamped; never write them to the diagnostics log.
 */
data class ActivityItem(
    val id: String,
    val kind: ActivityKind,
    val state: ActivityState,
    val label: String,
    val tool: String? = null,
    val startedAt: Double? = null,
    val endedAt: Double? = null,
    val summary: String? = null,
    val detail: String? = null,
) {
    companion object {
        /** The id of the item that says where the turn was answered. */
        const val SERVED_ID = "served"

        /** The label of the served item for a turn the phone answered by itself. */
        const val LOCAL_SERVED_LABEL = "Answered on the phone"

        /**
         * The label of the served item for a reply the phone's smaller model gave because the Mac
         * was unreachable. The fallback is only honest if it is visible (issue #290), so this is
         * the one place the reason is stated.
         */
        const val OFFLINE_SERVED_LABEL = "Answered on-device, your Mac was unreachable"

        /** The label of the served item for a turn the Mac answered with [model]. */
        fun macServedLabel(model: String): String = "Answered by $model on your Mac"

        /** A settled served item with [label]. */
        fun served(label: String) = ActivityItem(SERVED_ID, ActivityKind.Served, ActivityState.Done, label)
    }
}

/** Wire shape of a `sotto.activity` stream event (docs/specs/api.md section 8). */
@Serializable
data class ActivityEventWire(
    val item: ActivityItemWire,
)

/**
 * Wire shape of one activity item, shared by the stream event and stored messages. Every field
 * is optional so a newer or odd Mac never fails the decode; [toActivityItem] rejects an item
 * that lacks what the phone needs.
 */
@Serializable
data class ActivityItemWire(
    val id: String? = null,
    val kind: String? = null,
    val state: String? = null,
    val label: String? = null,
    val tool: String? = null,
    @SerialName("started_at")
    val startedAt: Double? = null,
    @SerialName("ended_at")
    val endedAt: Double? = null,
    val summary: String? = null,
    val detail: String? = null,
)

/**
 * Maps a wire item to an [ActivityItem].
 *
 * @return the item, or `null` when the id or the label is missing or blank. An unknown or
 *   missing kind or state becomes `Unknown`.
 */
fun ActivityItemWire.toActivityItem(): ActivityItem? {
    val itemId = id?.takeIf(String::isNotBlank)
    val itemLabel = label?.takeIf(String::isNotBlank)
    return if (itemId == null || itemLabel == null) {
        null
    } else {
        ActivityItem(
            id = itemId,
            kind = kind.toKind(),
            state = state.toState(),
            label = itemLabel,
            tool = tool,
            startedAt = startedAt,
            endedAt = endedAt,
            summary = summary,
            detail = detail,
        )
    }
}

private fun String?.toKind(): ActivityKind =
    when (this) {
        "tool" -> ActivityKind.Tool
        "context" -> ActivityKind.Context
        "thinking" -> ActivityKind.Thinking
        "served" -> ActivityKind.Served
        else -> ActivityKind.Unknown
    }

private fun String?.toState(): ActivityState =
    when (this) {
        "running" -> ActivityState.Running
        "done" -> ActivityState.Done
        "failed" -> ActivityState.Failed
        "skipped" -> ActivityState.Skipped
        else -> ActivityState.Unknown
    }
