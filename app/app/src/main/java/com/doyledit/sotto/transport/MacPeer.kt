// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.transport

import kotlinx.serialization.Serializable

/**
 * The paired Mac's reachability, as recorded at pairing time (transport spec 6.3):
 * its [nodeId] plus the optional [relayUrl] and [directAddresses] hints the dialer
 * uses to reach it. The NodeId alone suffices when a relay or discovery can resolve
 * the node; the hints make a direct dial possible, for example two nodes on one LAN.
 *
 * @property nodeId the Mac's iroh NodeId, lowercase hex, the credential dialed by.
 * @property relayUrl the Mac's home relay, if one is known.
 * @property directAddresses known `host:port` addresses to try for a direct connection.
 */
@Serializable
data class MacPeer(
    val nodeId: String,
    val relayUrl: String? = null,
    val directAddresses: List<String> = emptyList(),
)
