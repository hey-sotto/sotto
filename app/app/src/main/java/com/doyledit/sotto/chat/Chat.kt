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
 */
data class Chat(
    val id: String,
    val title: String? = null,
    val createdAt: Double = 0.0,
    val projectId: String? = null,
)
