// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

/**
 * Manages the canonical chat list on the Mac orchestrator (docs/specs/data-and-rest.md
 * sections 4.4 to 4.9) over the iroh sidecar: list, rename, delete, and load a chat's
 * messages. There is no create: a chat is created by the first turn sent without a chat id,
 * which the conversation then binds to (docs/specs/api.md 7.3, issue #444).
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
     * Lists the owner's chats, most recently active first, following every page.
     *
     * @param hidden which hidden voice chats to include; the default [HiddenFilter.ANY]
     *     lists everything, since the server's own default leaves hidden chats out and the
     *     drawer needs to count them.
     * @return the chats, or an empty list when none exist.
     */
    suspend fun list(hidden: HiddenFilter = HiddenFilter.ANY): List<Chat>

    /**
     * Lists one project's chats, most recently active first, following every page. The Mac
     * filters by `project_id` (data-and-rest.md 4.5), so only that project's chats travel; this
     * default reads every chat and filters here, for a client without the filter.
     *
     * @param projectId the project whose chats to list (a real project id, never "none").
     * @param hidden which hidden voice chats to include.
     * @return the project's chats, or an empty list when it has none.
     */
    suspend fun listInProject(
        projectId: String,
        hidden: HiddenFilter = HiddenFilter.ANY,
    ): List<Chat> = list(hidden).filter { it.projectId == projectId }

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

    /**
     * Changes a chat's flags or project. Only the arguments given (non-null) are sent, so
     * every other field keeps its stored value (data-and-rest.md 4.8).
     *
     * @param id the chat to change.
     * @param pinned pin or unpin the chat.
     * @param hidden only `false` is accepted by the Mac: it keeps a voice chat in the list.
     * @param shared whether the chat feeds its project's notes.
     * @param projectId the project to move the chat into. Always a real project id: moving
     *     to "No project" names the default project's id, never null.
     * @return the updated chat.
     * @throws IllegalArgumentException when every field is null (an empty PATCH would clear the
     *     chat's title) or when [hidden] is true (the Mac never lets a client hide a chat); both
     *     are refused before any request is sent.
     */
    suspend fun update(
        id: String,
        pinned: Boolean? = null,
        hidden: Boolean? = null,
        shared: Boolean? = null,
        projectId: String? = null,
    ): Chat

    /**
     * Asks the Mac to warm the prompt for a chat's next turn. Fire and forget: a failure is
     * logged and swallowed, never thrown.
     *
     * @param id the chat the owner just opened.
     */
    suspend fun warm(id: String)
}

/** Which hidden voice chats a chat listing includes, sent as the `hidden` query literal. */
enum class HiddenFilter(val wire: String) {
    /** Hidden and visible chats together. */
    ANY("any"),

    /** Only the hidden voice chats (the "Voice commands" screen). */
    ONLY("true"),

    /** Only the chats in the list, no hidden voice chats. */
    EXCLUDE("false"),
}
