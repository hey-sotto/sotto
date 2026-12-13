// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

/**
 * A decoded event from a streamed chat completion (docs/specs/api.md section 8.3).
 *
 * The five-step SSE sequence maps onto these variants: the role-first chunk becomes
 * [RoleStarted], each content chunk a [Delta], the terminal chunk a [Completed], the
 * `[DONE]` sentinel a [Done], and a mid-stream error envelope a [Failed]. The
 * usage-only chunk carries no user-visible information and is decoded to `null`.
 *
 * [ServedLocally] is the one variant with no wire counterpart: it is synthesized by the
 * on-device fallback client, never decoded by [ChatStreamParser], so a turn the phone
 * answered by itself cannot be mistaken for one the Mac answered.
 *
 * [ServedBy] is metadata, not content: the tunneling client reads it off the chunks'
 * `model` field and emits it once per turn, before the first event of the first chunk
 * that names a model. Only the Mac path emits it.
 *
 * [Routed] is metadata too: the ids the Mac echoed in the response headers (api.md 7.4),
 * emitted once, before any SSE event, so the conversation can bind to the chat the turn
 * landed in even if the stream later fails. Only the Mac path emits it.
 */
sealed interface StreamEvent {
    /** The role-first chunk: generation has begun, no content yet. */
    data object RoleStarted : StreamEvent

    /** The Mac filed this turn under [projectId] and [chatId] (either may be absent). */
    data class Routed(val projectId: String?, val chatId: String?) : StreamEvent

    /** The Mac is answering this turn with [model], the tag its chunks name. */
    data class ServedBy(val model: String) : StreamEvent

    /** This turn is being answered by the phone's on-device model, not by the Mac. */
    data object ServedLocally : StreamEvent

    /** A content fragment to append, in order, to the in-flight assistant message. */
    data class Delta(val content: String) : StreamEvent

    /** The terminal chunk carrying the only non-null `finish_reason`. */
    data class Completed(val finishReason: String) : StreamEvent

    /** A mid-stream error envelope; the turn has failed and the stream is over. */
    data class Failed(val message: String, val code: String?) : StreamEvent

    /** An agent-activity item from a `sotto.activity` event; replaces any earlier item with its id. */
    data class Activity(val item: ActivityItem) : StreamEvent

    /** The `[DONE]` sentinel: the stream completed successfully. */
    data object Done : StreamEvent
}
