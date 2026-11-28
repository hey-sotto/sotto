// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.outbox

/**
 * One `POST /v1/local-turns` request.
 *
 * Arguments:
 *     headers: The routing headers (`X-Sotto-Chat-Id`, `X-Sotto-Project-Id`, `X-Sotto-Origin`).
 *     body: The JSON record.
 *     peer: The NodeId of the Mac the record was made for. A transport refuses to send it to any other.
 */
class LocalTurnRequest(
    val headers: Map<String, String>,
    val body: String,
    val peer: String? = null,
)

/**
 * The Mac's answer.
 *
 * Arguments:
 *     status: The HTTP status.
 *     body: The response body, read whole.
 */
class LocalTurnReply(
    val status: Int,
    val body: String,
)

/**
 * The HTTP seam under the flusher. It returns an answered request (any status) and throws for a
 * transport failure or a reply with no status line. Production is [TunnelingLocalTurnTransport];
 * tests supply a fake.
 */
fun interface LocalTurnTransport {
    /** Send [request] and return the Mac's answer. */
    suspend fun post(request: LocalTurnRequest): LocalTurnReply
}

/** Where the outbox says what it dropped or stopped on. Counts and fixed words only, never text. */
fun interface OutboxLog {
    /** Record [message]; it never carries a transcript, id or name. */
    fun warn(message: String)

    companion object {
        /** Discards everything. */
        val None = OutboxLog {}
    }
}
