// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.transport

/**
 * A hardcoded Mac peer for bring-up on the developer's LAN, standing in for the SAS
 * pairing flow that will supply this at runtime. It is the laptop listener's NodeId
 * plus its advertised LAN address, so the phone can dial it directly over wifi.
 *
 * TEMPORARY: replace with the paired [MacPeer] once the pairing UI lands.
 */
object DevMacPeer {
    const val NODE_ID = "5660d5c84571639dddf3f692262f183f0842ab0c36f246bf1deaecec7d8bf7de"
    val DIRECT_ADDRESSES = listOf("192.0.2.11:60900")

    fun macPeer() = MacPeer(nodeId = NODE_ID, directAddresses = DIRECT_ADDRESSES)
}
