// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.outbox

import com.doyledit.sotto.chat.SidecarHttpExchange
import com.doyledit.sotto.diagnostics.LinkEventCollapser
import com.doyledit.sotto.transport.MacPeer
import com.doyledit.sotto.transport.SidecarConnector
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.serialization.json.Json

/**
 * The production [LocalTurnTransport]: one `POST /v1/local-turns` over the iroh tunnel, through
 * the same [SidecarHttpExchange] every REST client uses, so a cancelled send closes its socket
 * (`useConnection`) and a link failure reaches the diagnostics log as a DATA event.
 *
 * The peer is read per send: the outbox outlives a pairing. A phone with no pairing fails the send
 * and dials nothing. A reply with no status line is a failure, never an answer.
 *
 * Arguments:
 *     connector: Opens one duplex connection to the local sidecar per send.
 *     macPeer: Reads the paired Mac, or null when unpaired.
 *     ioDispatcher: The dispatcher the blocking socket work runs on.
 *     linkEvents: Where each request's outcome goes in the diagnostics log.
 */
class TunnelingLocalTurnTransport(
    private val connector: SidecarConnector,
    private val macPeer: () -> MacPeer?,
    private val ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
    private val linkEvents: LinkEventCollapser = LinkEventCollapser.None,
) : LocalTurnTransport {
    override suspend fun post(request: LocalTurnRequest): LocalTurnReply {
        val peer = checkNotNull(macPeer()) { "no paired Mac to report to" }
        // The pairing can change between the outbox reading it and this send; a record never goes to another Mac.
        check(request.peer == null || request.peer == peer.nodeId) { "the paired Mac changed; the record stays queued" }
        val response =
            SidecarHttpExchange(connector, peer, ioDispatcher, Json, linkEvents)
                .send("POST", PATH, request.body, request.headers)
        check(response.answered) { "the Mac closed the link before it answered" }
        return LocalTurnReply(response.code, response.body)
    }

    private companion object {
        const val PATH = "/v1/local-turns"
    }
}
