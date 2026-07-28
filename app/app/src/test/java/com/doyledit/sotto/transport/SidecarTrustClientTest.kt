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

/**
 * The app side of `trust.revoke` (docs/specs/transport.md section 5.3), which is what the
 * settings screen's unpair runs. The revocation has to reach the sidecar rather than being a
 * local file delete, because only the sidecar can tear down a live connection from the peer.
 */
class SidecarTrustClientTest {
    private class FakeConnector(private val response: String) : SidecarConnector {
        val sent = ByteArrayOutputStream()

        override suspend fun open() = DuplexStream(ByteArrayInputStream((response + "\n").toByteArray()), sent)
    }

    private val nodeId = "5660d5c8"

    @Test
    fun revokeNamesThePeerAndReportsWhatItToreDown() =
        runBlocking {
            val connector =
                FakeConnector("""{"id":"1","ok":true,"result":{"revoked_node_id":"$nodeId","torn_down":2}}""")

            val outcome = SidecarTrustClient(connector).revoke(nodeId)

            assertEquals(2, outcome.tornDown)
            val sent = connector.sent.toByteArray().decodeToString()
            assertTrue(sent.contains("\"method\":\"trust.revoke\""))
            assertTrue(sent.contains("\"node_id\":\"$nodeId\""))
        }

    @Test
    fun revokeThrowsWhenTheSidecarDoesNotKnowThePeer() =
        runBlocking {
            val connector =
                FakeConnector("""{"id":"1","ok":false,"error":{"code":"not_paired","message":"no such peer"}}""")

            val error =
                assertThrows(TrustException::class.java) {
                    runBlocking { SidecarTrustClient(connector).revoke(nodeId) }
                }
            assertTrue(error.message!!.contains("no such peer"))
        }
}
