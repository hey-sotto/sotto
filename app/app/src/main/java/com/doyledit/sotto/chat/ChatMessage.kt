// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

/**
 * Who authored a turn in the conversation. Mirrors the `role` field of the chat
 * completions contract (docs/specs/api.md section 5); `system` messages are not
 * rendered, so only the two visible roles are modelled here.
 */
enum class Role { User, Assistant }

/**
 * A single rendered turn in the conversation.
 *
 * [isStreaming] is true while an assistant turn is still receiving `delta.content`
 * chunks; the UI uses it to show a live cursor and to keep the send action disabled.
 * A finished or user-authored message is never streaming.
 *
 * [servedOnDevice] marks an assistant turn the phone's own model answered because the Mac
 * was unreachable. It is surfaced in the transcript rather than kept internal: a smaller
 * model's answer must never read as the Mac's.
 *
 * [silent] marks a phone-handled reply the voice loop must not speak (a media key that worked
 * plays an earcon instead). The text is still stored and shown.
 *
 * [failed] marks an assistant turn that ended in an error, so its header can settle to a plain
 * failed line instead of vanishing when it has no step and no served line.
 *
 * [activity] is what the agent did for this turn, in first-seen order, one entry per id.
 */
data class ChatMessage(
    val role: Role,
    val content: String,
    val isStreaming: Boolean = false,
    val servedOnDevice: Boolean = false,
    val silent: Boolean = false,
    val failed: Boolean = false,
    val activity: List<ActivityItem> = emptyList(),
)
