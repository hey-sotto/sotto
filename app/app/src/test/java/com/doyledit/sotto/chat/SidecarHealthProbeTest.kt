// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import com.doyledit.sotto.transport.DuplexStream
import com.doyledit.sotto.transport.MacPeer
import com.doyledit.sotto.transport.SidecarConnector
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
import java.io.IOException

private const val PROBE_MAC = "5660d5c84571639dddf3f692262f183f0842ab0c36f246bf1deaecec7d8bf7de"
private const val PROBE_HELLO_OK =
    """{"id":"1","ok":true,"result":{"protocol_version":1,"role":"dial",""" +
        """"node_id":"$PROBE_MAC","sidecar_version":"0.1.0","tcp_port":0}}"""
private const val PROBE_TUNNEL_OK = """{"id":"2","ok":true,"result":{"direct":true,"relay_url":null}}"""

/**
 * Unit tests for [SidecarHealthProbe], the production reachability check behind the chat
 * link status. It dials the paired Mac over the sidecar tunnel and asks the orchestrator
 * for its liveness probe (`GET /health`, docs/specs/api.md), which is peer-exempt so no
 * authorization state can make a live Mac read as offline.
 */
class SidecarHealthProbeTest {
    private class FakeConnector(private val server: ByteArray?) : SidecarConnector {
        val sent = ByteArrayOutputStream()
        var opens = 0

        override suspend fun open(): DuplexStream {
            opens++
            val bytes = server ?: throw IOException("the sidecar socket is not up")
            return DuplexStream(ByteArrayInputStream(bytes), sent)
        }
    }

    private fun server(http: String): ByteArray = (PROBE_HELLO_OK + "\n" + PROBE_TUNNEL_OK + "\n" + http).toByteArray()

    private fun health(status: String): String {
        val body = """{"status":"ok","version":"0.1.0"}"""
        return buildString {
            append("HTTP/1.1 $status\r\n")
            append("Content-Type: application/json\r\n")
            append("Content-Length: ${body.toByteArray().size}\r\n")
            append("Connection: close\r\n\r\n")
            append(body)
        }
    }

    @Test
    fun reportsReachableWhenTheMacAnswersItsHealthProbe() =
        runBlocking {
            val connector = FakeConnector(server(health("200 OK")))
            val probe = SidecarHealthProbe(connector, { MacPeer(PROBE_MAC) }, Dispatchers.Unconfined)

            assertTrue(probe.reachable())

            val request = connector.sent.toByteArray().decodeToString()
            assertTrue(request, request.contains("GET /health HTTP/1.1"))
            assertTrue(request, request.contains("\"method\":\"tunnel.open\""))
            assertTrue(request, request.contains(PROBE_MAC))
        }

    @Test
    fun reportsUnreachableWhenTheMacAnswersWithAnError() =
        runBlocking {
            val connector = FakeConnector(server(health("503 Service Unavailable")))
            val probe = SidecarHealthProbe(connector, { MacPeer(PROBE_MAC) }, Dispatchers.Unconfined)

            assertFalse(probe.reachable())
        }

    @Test
    fun reportsUnreachableWhenTheSidecarCannotBeOpened() =
        runBlocking {
            val connector = FakeConnector(server = null)
            val probe = SidecarHealthProbe(connector, { MacPeer(PROBE_MAC) }, Dispatchers.Unconfined)

            assertFalse(probe.reachable())
        }

    @Test
    fun reportsUnreachableWhenTheTunnelIsRefused() =
        runBlocking {
            val refused =
                PROBE_HELLO_OK + "\n" +
                    """{"id":"2","ok":false,"error":{"code":"dial_timeout","message":"deadline"}}""" + "\n"
            val connector = FakeConnector(refused.toByteArray())
            val probe = SidecarHealthProbe(connector, { MacPeer(PROBE_MAC) }, Dispatchers.Unconfined)

            assertFalse(probe.reachable())
        }

    @Test
    fun anUnpairedPhoneIsNeverDialed() =
        runBlocking {
            val connector = FakeConnector(server(health("200 OK")))
            val probe = SidecarHealthProbe(connector, { null }, Dispatchers.Unconfined)

            assertFalse(probe.reachable())
            assertEquals("no NodeId means no dial", 0, connector.opens)
        }

    @Test
    fun thePeerIsReReadPerProbeSoAMidSessionPairingLands() =
        runBlocking {
            var peer: MacPeer? = null
            val connector = FakeConnector(server(health("200 OK")))
            val probe = SidecarHealthProbe(connector, { peer }, Dispatchers.Unconfined)

            assertFalse(probe.reachable())
            peer = MacPeer(PROBE_MAC)
            assertTrue(probe.reachable())
        }
}
