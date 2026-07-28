// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.transport

import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.intOrNull
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put

/** What a revocation did: whether the peer was known, and how many live links it tore down. */
data class RevokeOutcome(
    val tornDown: Int = 0,
)

/**
 * The trust half of the local sidecar's control surface (docs/specs/transport.md section 5.3).
 *
 * Unpairing goes through here rather than deleting `trust.json`, and the difference matters
 * twice. The sidecar holds the trust store in memory and rewrites the whole document on the
 * next pairing, so a file deleted behind its back comes back with the old peer still in it. And
 * `trust.revoke` tears down any live connection from that peer immediately, which a file delete
 * cannot do: the spec requires a revoked Mac to stop being able to reach this phone at once,
 * not at the next launch.
 *
 * Arguments:
 *     connector: Opens the local sidecar control socket.
 *     ioDispatcher: The dispatcher the blocking socket work runs on.
 *     json: The codec, configured to ignore unknown fields.
 */
class SidecarTrustClient(
    private val connector: SidecarConnector,
    private val ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
    private val json: Json = Json { ignoreUnknownKeys = true },
) {
    private val rpc = SidecarRpc(connector, json, ioDispatcher)

    /**
     * Revoke a trusted peer and drop any live connection it holds.
     *
     * Arguments:
     *     nodeId: The peer's NodeId, lowercase hex.
     * Returns:
     *     What the revocation tore down.
     * Throws:
     *     TrustException: If the sidecar rejected the call or the peer was not in the store.
     */
    suspend fun revoke(nodeId: String): RevokeOutcome {
        val result =
            rpc.call("trust.revoke", buildJsonObject { put("node_id", nodeId) }, ::TrustException)
        return RevokeOutcome(tornDown = result["torn_down"]?.jsonPrimitive?.intOrNull ?: 0)
    }
}

/** A trust-store call the sidecar rejected. */
class TrustException(message: String) : Exception(message)
