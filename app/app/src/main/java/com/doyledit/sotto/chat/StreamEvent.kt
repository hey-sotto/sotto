// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

/**
 * A decoded event from a streamed chat completion (docs/specs/api.md section 8.3).
 *
 * The five-step SSE sequence maps onto these variants: the role-first chunk becomes
 * [RoleStarted], each content chunk a [Delta], the terminal chunk a [Completed], the
 * `[DONE]` sentinel a [Done], and a mid-stream error envelope a [Failed]. The
 * usage-only chunk carries no user-visible information and is decoded to `null`.
 */
sealed interface StreamEvent {
    /** The role-first chunk: generation has begun, no content yet. */
    data object RoleStarted : StreamEvent

    /** A content fragment to append, in order, to the in-flight assistant message. */
    data class Delta(val content: String) : StreamEvent

    /** The terminal chunk carrying the only non-null `finish_reason`. */
    data class Completed(val finishReason: String) : StreamEvent

    /** A mid-stream error envelope; the turn has failed and the stream is over. */
    data class Failed(val message: String, val code: String?) : StreamEvent

    /** The `[DONE]` sentinel: the stream completed successfully. */
    data object Done : StreamEvent
}
