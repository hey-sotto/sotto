// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

/**
 * The chat on the Mac a conversation is bound to, sent with every turn of that conversation
 * as `X-Sotto-Chat-Id` and `X-Sotto-Project-Id` (docs/specs/api.md 7.1) so the turn appends
 * to that chat instead of starting a new one (issue #444).
 *
 * Both ids are sent because the Mac resolves a chat under its project: a `chat_id` that does
 * not belong to the resolved project is a `404 chat_not_found` (api.md 7.3, rule 4), and an
 * absent project resolves to the Mac's default one. A conversation with no binding sends
 * neither id, and the Mac creates and titles a chat on its first turn, then echoes the ids
 * (api.md 7.4) for the conversation to adopt.
 *
 * A binding with a project and no chat is a new chat started inside a project ("New chat in
 * this project"): its first turn sends only the project, so the Mac creates the chat there, and
 * the conversation adopts the echoed chat like any new one.
 *
 * @property chatId the chat every turn of this conversation appends to, or null before the
 *     first turn of a new chat in [projectId].
 * @property projectId the project that owns the chat, or null for a chat the Mac listed with
 *     no project.
 */
data class ChatBinding(
    val chatId: String?,
    val projectId: String?,
)
