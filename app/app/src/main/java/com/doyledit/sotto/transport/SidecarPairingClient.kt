// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.transport

import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put

/** The 6-digit SAS the phone shows after accepting a ticket, plus the Mac it dialed. */
data class PairAccepted(val sas: String, val peerNodeId: String)

/**
 * Drives the phone side of SAS pairing over the local sidecar control socket
 * (transport spec 6). [accept] dials the Mac named by a scanned ticket and returns
 * the short authentication string to show the user; after the user confirms the code
 * matches the one on the Mac, [confirm] finalizes mutual trust. Each call is one
 * NDJSON request/response on its own connection, since the sidecar holds the pairing
 * state across them.
 */
class SidecarPairingClient(
    private val connector: SidecarConnector,
    private val ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
    private val json: Json = Json { ignoreUnknownKeys = true },
) {
    /**
     * Accept a pairing ticket: dial the Mac and derive the SAS to display.
     *
     * @param ticket the base32 ticket scanned from the Mac.
     * @return the SAS digits and the Mac's NodeId.
     * @throws PairingException if the sidecar rejects the accept.
     */
    suspend fun accept(ticket: String): PairAccepted {
        val result =
            call(
                "pair.accept",
                buildJsonObject {
                    put("ticket", ticket)
                    put("label", "phone")
                },
            )
        val sas = result["sas"]?.jsonPrimitive?.content
        val peer = result["peer_node_id"]?.jsonPrimitive?.content
        if (sas == null || peer == null) throw PairingException("pairing response missing sas")
        return PairAccepted(sas = sas, peerNodeId = peer)
    }

    /**
     * Confirm (or reject) that the SAS matched the one shown on the Mac.
     *
     * @param matched whether the human confirmed the codes are identical.
     * @throws PairingException if the sidecar rejects the confirm.
     */
    suspend fun confirm(matched: Boolean) {
        call("pair.confirm", buildJsonObject { put("match", matched) })
    }

    /**
     * Abort the pairing in flight: drops an open offer, or ends one that is waiting on the peer.
     * Safe to call when nothing is pending.
     */
    suspend fun cancel() {
        call("pair.cancel", buildJsonObject { })
    }

    private val rpc = SidecarRpc(connector, json, ioDispatcher)

    private suspend fun call(
        method: String,
        params: JsonObject,
    ): JsonObject = rpc.callCoded(method, params) { message, code -> PairingException(message, code) }
}

/**
 * A pairing attempt the sidecar rejected.
 *
 * @property code the sidecar's `error.code` (`pairing_expired`, `pairing_mismatch`), or null for
 *     a transport fault with no code. Tell failures apart by this, never by [message].
 */
class PairingException(message: String, val code: String? = null) : Exception(message)
