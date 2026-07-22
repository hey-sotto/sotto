// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

/**
 * A placeholder [ChatsClient] for the pre-transport build (the stub ViewModel factory
 * and tests that do not exercise chat management). It keeps no state: the list is empty,
 * create and rename echo a single local chat, and delete is a no-op. Swapping in
 * [TunnelingChatsClient] changes nothing upstream.
 */
object StubChatsClient : ChatsClient {
    override suspend fun list(): List<Chat> = emptyList()

    override suspend fun create(title: String?): Chat = Chat(id = LOCAL_ID, title = title?.ifBlank { null })

    override suspend fun rename(
        id: String,
        title: String?,
    ): Chat = Chat(id = id, title = title?.ifBlank { null })

    override suspend fun delete(id: String) = Unit

    override suspend fun messages(id: String): List<ChatMessage> = emptyList()

    private const val LOCAL_ID = "local"
}
