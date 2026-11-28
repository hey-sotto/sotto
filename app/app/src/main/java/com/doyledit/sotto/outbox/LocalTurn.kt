// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.outbox

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject

/**
 * The tool a phone-handled exchange ran, as `POST /v1/local-turns` carries it (api.md 7.9).
 *
 * Arguments:
 *     name: One of the five covered tools.
 *     status: `ok`, `denied`, `error`, `unavailable` or `timeout`, as the executor reported it.
 *     arguments: The arguments the tool ran with (`{}` for a tool that takes none).
 *     errorCode: The executor's error code, at most 64 characters, or null on success.
 */
@Serializable
data class LocalTurnTool(
    val name: String,
    val status: String,
    val arguments: JsonObject,
    @SerialName("error_code") val errorCode: String? = null,
)

/**
 * One phone-handled exchange, the body of `POST /v1/local-turns`. It is the only request body
 * the outbox sends; routing travels as headers.
 *
 * Arguments:
 *     turnId: The id the voice loop minted for the spoken turn; the Mac's idempotency key.
 *     occurredAt: Unix seconds on the phone's clock when the exchange happened.
 *     user: The punctuated final transcript the chat shows.
 *     assistant: The reply the phone gave.
 *     tool: The action the phone ran, or null for a reply with none (the time).
 */
@Serializable
data class LocalTurnRecord(
    @SerialName("turn_id") val turnId: String,
    @SerialName("occurred_at") val occurredAt: Double,
    val user: String,
    val assistant: String,
    val tool: LocalTurnTool? = null,
)

/**
 * A record waiting in the outbox, with the routing it is sent under.
 *
 * Arguments:
 *     record: What is sent.
 *     key: The local conversation key: records of one conversation share it, and the chat id a
 *         response or a completion reports for the key is written into every record still queued.
 *     chatId: The `X-Sotto-Chat-Id` to send, or null for a conversation with no chat yet.
 *     projectId: The `X-Sotto-Project-Id` to send, or null.
 *     wake: Whether the record came from the wake overlay (`X-Sotto-Origin: wake`).
 *     peer: The NodeId of the Mac the phone was paired with when the exchange happened, so a record
 *         never reaches another Mac.
 */
@Serializable
data class QueuedLocalTurn(
    val record: LocalTurnRecord,
    val key: String,
    val chatId: String? = null,
    val projectId: String? = null,
    val wake: Boolean = false,
    val peer: String? = null,
)

/**
 * Everything the outbox persists.
 *
 * Arguments:
 *     turns: The queue, oldest first.
 *     halted: The `peer|app version` stamp under which the Mac answered as if it had no route, or
 *         null. Flushing stays off while the stamp still matches, so a new pairing or an app
 *         update tries again.
 */
@Serializable
data class OutboxSnapshot(
    val turns: List<QueuedLocalTurn> = emptyList(),
    val halted: String? = null,
)

/** The JSON codec for both the request body and the persisted file. */
internal val OutboxJson =
    Json {
        explicitNulls = true
        encodeDefaults = true
        ignoreUnknownKeys = true
    }

/**
 * The chat the Mac filed a reported exchange under.
 *
 * Arguments:
 *     key: The conversation key the exchange was said in.
 *     chatId: The chat the Mac echoed.
 *     projectId: The chat's project, when the Mac named one.
 */
data class LocalTurnEcho(
    val key: String,
    val chatId: String,
    val projectId: String?,
)
