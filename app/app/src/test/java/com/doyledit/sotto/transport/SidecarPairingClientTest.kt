// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.transport

import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream

class SidecarPairingClientTest {
    private class FakeConnector(private val response: String) : SidecarConnector {
        val sent = ByteArrayOutputStream()

        override suspend fun open() = DuplexStream(ByteArrayInputStream((response + "\n").toByteArray()), sent)
    }

    @Test
    fun acceptReturnsTheSasAndPeerAndSendsTheTicket() =
        runBlocking {
            val connector =
                FakeConnector(
                    """{"id":"1","ok":true,"result":{"sas":"481920","peer_node_id":"5660d5c8"}}""",
                )
            val result = SidecarPairingClient(connector).accept("TICKET32")

            assertEquals("481920", result.sas)
            assertEquals("5660d5c8", result.peerNodeId)
            val sent = connector.sent.toByteArray().decodeToString()
            assertTrue(sent.contains("\"method\":\"pair.accept\""))
            assertTrue(sent.contains("TICKET32"))
        }

    @Test
    fun acceptThrowsOnASidecarError() =
        runBlocking {
            val connector =
                FakeConnector(
                    """{"id":"1","ok":false,"error":{"code":"bad_params","message":"ticket has expired"}}""",
                )
            val error =
                assertThrows(PairingException::class.java) {
                    runBlocking { SidecarPairingClient(connector).accept("X") }
                }
            assertTrue(error.message!!.contains("expired"))
        }

    @Test
    fun confirmSendsTheMatchedDecision() =
        runBlocking {
            val connector = FakeConnector("""{"id":"1","ok":true,"result":{"trusted_node_id":"5660"}}""")
            SidecarPairingClient(connector).confirm(matched = true)

            assertTrue(connector.sent.toByteArray().decodeToString().contains("\"match\":true"))
        }
}
