// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.transport

import org.junit.Assert.assertEquals
import org.junit.Test

class PairingTicketTest {
    // BASE32_NOPAD of the ticket JSON for a Mac at 192.168.50.10:60900 with a relay.
    private val encoded =
        "PMRG433EMVPWSZBCHIRDKNRWGBSDKYZYGQ2TOMJWGM4WIZDEMYZWMNRZGIZDMMTGGE4DGZRQHA2DEYLC" +
            "GBRTGNTGGI2DMYTGGFSGKYLFMNSWGN3EHBRGMN3EMURCYITSMVWGC6K7OVZGYIR2EJUHI5DQOM5C6L3S" +
            "MVWGC6JOMV4GC3LQNRSS6IRMEJSGS4TFMN2F6YLEMRZGK43TMVZSEOS3EIYTSMROGE3DQLRVGAXDCMB2" +
            "GYYDSMBQEJOSYITON5XGGZJCHIRDAMBRGEZDEMZTGQ2DKNJWGY3TOIRMEJSXQ4DJOJSXGX3BOQRDUOJZ" +
            "HE4TSOJZHE4TS7I"

    @Test
    fun decodesTheMacPeerFromATicket() {
        val peer = PairingTicket.decode(encoded)

        assertEquals(
            "5660d5c84571639dddf3f692262f183f0842ab0c36f246bf1deaecec7d8bf7de",
            peer.nodeId,
        )
        assertEquals("https://relay.example/", peer.relayUrl)
        assertEquals(listOf("192.168.50.10:60900"), peer.directAddresses)
    }
}
