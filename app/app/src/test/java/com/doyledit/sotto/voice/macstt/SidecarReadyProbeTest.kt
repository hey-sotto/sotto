// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.macstt

import com.doyledit.sotto.transport.DuplexStream
import com.doyledit.sotto.transport.MacPeer
import com.doyledit.sotto.transport.SidecarConnector
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream

private const val MAC = "5660d5c84571639dddf3f692262f183f0842ab0c36f246bf1deaecec7d8bf7de"
private const val HELLO_OK =
    """{"id":"1","ok":true,"result":{"protocol_version":1,"role":"dial",""" +
        """"node_id":"$MAC","sidecar_version":"0.1.0","tcp_port":0}}"""
private const val TUNNEL_OK = """{"id":"2","ok":true,"result":{"direct":true,"relay_url":null}}"""
private const val SLOW_READY_MS = 400L
private const val FAST_HEALTH_MS = 20L

class SidecarReadyProbeTest {
    private var now = 0L

    /** One scripted reply per opened connection, in order; each open costs [costs] fake milliseconds. */
    private inner class FakeConnector(
        private val replies: List<String>,
        private val costs: List<Long>,
    ) : SidecarConnector {
        val written = mutableListOf<ByteArrayOutputStream>()

        override suspend fun open(): DuplexStream {
            val index = written.size
            now += costs[index]
            val sent = ByteArrayOutputStream()
            written += sent
            return DuplexStream(ByteArrayInputStream(server(replies[index])), sent)
        }
    }

    private fun server(httpResponse: String) = (HELLO_OK + "\n" + TUNNEL_OK + "\n" + httpResponse).toByteArray()

    private fun http(
        status: String,
        body: String,
    ) = "HTTP/1.1 $status\r\nContent-Type: application/json\r\n" +
        "Content-Length: ${body.toByteArray().size}\r\nConnection: close\r\n\r\n$body"

    private fun probe(connector: SidecarConnector) = SidecarReadyProbe(connector, { MacPeer(MAC) }, clock = { now })

    @Test
    fun rttTimesTheCheapHealthRouteNotTheSlowReadinessRoute() =
        runBlocking {
            val connector =
                FakeConnector(
                    listOf(
                        http("200 OK", """{"status":"ok"}"""),
                        http("200 OK", """{"status":"ready","stt_available":true}"""),
                    ),
                    listOf(FAST_HEALTH_MS, SLOW_READY_MS),
                )
            val health = probe(connector).check()
            assertNotNull(health)
            assertEquals(FAST_HEALTH_MS, health!!.rttMillis)
            assertTrue(health.sttAvailable)
            val gate = MacLinkStatus.SKIP_RTT_MS
            assertTrue("a slow readiness route must not read as a slow link", health.rttMillis <= gate)
            assertTrue(String(connector.written[0].toByteArray()).contains("GET /health HTTP"))
            assertTrue(String(connector.written[1].toByteArray()).contains("GET /health/ready HTTP"))
        }

    @Test
    fun anUnansweredHealthRouteFailsTheProbe() =
        runBlocking {
            val connector = FakeConnector(listOf(""), listOf(FAST_HEALTH_MS))
            assertNull(probe(connector).check())
        }
}
