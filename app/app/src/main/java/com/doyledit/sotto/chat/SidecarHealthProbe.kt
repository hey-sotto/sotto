// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import com.doyledit.sotto.transport.LinkProbe
import com.doyledit.sotto.transport.MacPeer
import com.doyledit.sotto.transport.SidecarConnector
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.serialization.json.Json

/**
 * The production [LinkProbe]: it dials the paired Mac over the iroh tunnel and asks the
 * orchestrator for its liveness probe (`GET /health`, docs/specs/api.md section 4).
 *
 * That endpoint is the right target for the chat plane's link status. It is peer-exempt on
 * the orchestrator, so no authorization state can make a live Mac read as offline, and a
 * 200 proves the whole network path: the sidecar is up, the QUIC dial to the Mac succeeded
 * (directly or over the relay), and the orchestrator process behind it is answering HTTP. A
 * ping that only proved the tunnel opened would call a Mac with a dead orchestrator online.
 *
 * It deliberately stops there. `/health` is liveness, not readiness: a Mac whose model
 * engine is down still answers 200. That is the correct line for a *link* indicator, whose
 * job is to say whether the phone can reach the Mac, not whether the Mac can answer well.
 * A turn that the model then fails is a turn-level error, and the error banner's business.
 *
 * The peer is re-read per probe rather than captured, for the same reason
 * [PairingAwareChatCompletionsClient] resolves per turn: this probe outlives the trip to
 * the pairing screen, so a pairing done mid-session must land without a relaunch.
 *
 * Arguments:
 *     connector: Opens one duplex connection to the local sidecar per probe.
 *     macPeer: Reads the currently paired Mac, or null when this phone is unpaired.
 *     ioDispatcher: The dispatcher the blocking socket work runs on.
 *     json: The codec for the control handshake frames.
 */
class SidecarHealthProbe(
    private val connector: SidecarConnector,
    private val macPeer: () -> MacPeer?,
    private val ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
    private val json: Json = Json { ignoreUnknownKeys = true },
) : LinkProbe {
    override suspend fun reachable(): Boolean {
        // An unpaired phone has no NodeId to dial, so there is nothing to probe. The
        // status source keeps such a phone optimistic rather than showing it as offline.
        val peer = macPeer() ?: return false
        val exchange = SidecarHttpExchange(connector, peer, ioDispatcher, json)
        return runCatching { exchange.send("GET", HEALTH_PATH, null).ok }
            .onFailure { failure -> if (failure is CancellationException) throw failure }
            .getOrDefault(false)
    }

    private companion object {
        /** The orchestrator's liveness probe; it never touches a model (api.md section 4). */
        const val HEALTH_PATH = "/health"
    }
}
