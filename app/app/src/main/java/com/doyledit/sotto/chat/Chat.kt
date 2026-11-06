// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

/**
 * One conversation owned by the Mac, mirroring the Chat resource of
 * docs/specs/data-and-rest.md section 3.2. Only the fields the drawer needs to name a
 * chat, order the list, and address it for delete or rename are modelled here; the
 * server owns the id and the timestamp, and a chat's messages are fetched separately.
 *
 * A [title] of `null` is a chat the user never named; the UI renders it as "New chat".
 * [projectId] is the project that owns the chat (`null` for a project-less chat), which a
 * turn must send alongside the chat id to append to it (docs/specs/api.md 7.3).
 *
 * The organization fields mirror the same section: [origin] is `app` or `wake` (the
 * "Hey Sotto" overlay), [hidden] is a voice chat kept out of the list until promoted,
 * [pinned] and [shared] are the owner's flags, [lastActivityAt] is the list's sort key
 * (unix seconds), and [userTurns] counts the user turns the chat has recorded. An older
 * Mac that sends none of them decodes to the defaults.
 */
data class Chat(
    val id: String,
    val title: String? = null,
    val createdAt: Double = 0.0,
    val projectId: String? = null,
    val origin: String = "app",
    val hidden: Boolean = false,
    val pinned: Boolean = false,
    val shared: Boolean = false,
    val lastActivityAt: Double = 0.0,
    val userTurns: Int = 0,
)
