// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

/**
 * Manages the canonical chat list on the Mac orchestrator (docs/specs/data-and-rest.md
 * sections 4.4 to 4.9) over the iroh sidecar: list, create, rename, delete, and load a
 * chat's messages.
 *
 * The [ConversationViewModel] depends only on this narrow interface, not on the
 * transport. The production implementation ([TunnelingChatsClient]) dials the Mac over
 * the same sidecar tunnel the completions client uses; tests supply a fake, and
 * [StubChatsClient] serves an empty, non-persistent surface for the pre-transport build.
 *
 * Every method suspends and may throw on a transport fault or a non-2xx status; callers
 * catch and surface the failure rather than letting it crash the scope.
 */
interface ChatsClient {
    /**
     * Lists the owner's chats, most recent first.
     *
     * @return the chats, or an empty list when none exist.
     */
    suspend fun list(): List<Chat>

    /**
     * Creates a new, empty chat on the Mac.
     *
     * @param title an optional title; a null or blank title leaves the chat unnamed.
     * @return the created chat, with its server-assigned id.
     */
    suspend fun create(title: String? = null): Chat

    /**
     * Renames a chat, setting or clearing its title.
     *
     * @param id the chat to rename.
     * @param title the new title; a null or blank title clears it.
     * @return the updated chat.
     */
    suspend fun rename(
        id: String,
        title: String?,
    ): Chat

    /**
     * Deletes a chat and its messages on the Mac.
     *
     * @param id the chat to delete.
     */
    suspend fun delete(id: String)

    /**
     * Loads a chat's messages, oldest first, ready to render as a transcript. Roles the
     * UI does not render (system, tool) are dropped.
     *
     * @param id the chat whose history to load.
     * @return the messages, oldest first, or an empty list when the chat is empty.
     */
    suspend fun messages(id: String): List<ChatMessage>
}
