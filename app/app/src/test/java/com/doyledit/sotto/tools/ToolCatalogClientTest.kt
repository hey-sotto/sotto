// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import com.doyledit.sotto.tools.control.Risk
import com.doyledit.sotto.transport.DuplexStream
import com.doyledit.sotto.transport.MacPeer
import com.doyledit.sotto.transport.SidecarConnector
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
import java.io.IOException
import java.io.InputStream
import java.util.concurrent.CountDownLatch

private const val MAC = "5660d5c84571639dddf3f692262f183f0842ab0c36f246bf1deaecec7d8bf7de"
private const val HELLO_OK =
    """{"id":"1","ok":true,"result":{"protocol_version":1,"role":"dial",""" +
        """"node_id":"$MAC","sidecar_version":"0.1.0","tcp_port":0}}"""
private const val TUNNEL_OK = """{"id":"2","ok":true,"result":{"direct":true,"relay_url":null}}"""

/**
 * Drives the real catalog client against an in-memory [SidecarConnector] replaying what a live
 * sidecar returns (two ok control lines, then an HTTP/1.1 response), so no sidecar, socket or
 * network is needed. Covers `GET /v1/tools` (docs/specs/tools.md section 4.5).
 */
class ToolCatalogClientTest {
    private class FakeConnector(private val serverBytes: ByteArray) : SidecarConnector {
        val sent = ByteArrayOutputStream()

        override suspend fun open() = DuplexStream(ByteArrayInputStream(serverBytes), sent)
    }

    private fun response(
        status: String,
        body: String,
    ): ByteArray =
        (
            HELLO_OK + "\n" + TUNNEL_OK + "\n" +
                "HTTP/1.1 $status\r\nContent-Type: application/json\r\n" +
                "Content-Length: ${body.toByteArray().size}\r\nConnection: close\r\n\r\n$body"
        ).toByteArray()

    private val body =
        """{"tools":[""" +
            """{"name":"send_sms","display_name":"Send SMS","description":"Text someone.","risk":"high",""" +
            """"executor":"phone","backed_by":"SEND_SMS","capability":"sms"},""" +
            """{"name":"web_search","display_name":"Search the web","description":"Look it up.","risk":"low",""" +
            """"executor":"mac","backed_by":"server","capability":null},""" +
            """{"name":"odd","display_name":"Odd","description":"","risk":"extreme",""" +
            """"executor":"phone","backed_by":"x","capability":"x","future_field":1}]}"""

    private fun oneTool(extra: String): String {
        val fields = """"name":"web_search","display_name":"Search","risk":"low","executor":"mac""""
        return """{"tools":[{$fields$extra}]}"""
    }

    @Test
    fun decodesAnUnavailableReasonAndFlagsTheToolUnavailable() {
        val tool = ToolCatalogCodec.decode(oneTool(""","unavailable_reason":"no_search_backend"""")).single()

        assertEquals("no_search_backend", tool.unavailableReason)
        assertTrue(tool.unavailable)
    }

    @Test
    fun aMissingOrNullUnavailableReasonMeansAvailable() {
        for (extra in listOf("", ""","unavailable_reason":null""")) {
            val tool = ToolCatalogCodec.decode(oneTool(extra)).single()

            assertNull(tool.unavailableReason)
            assertFalse(tool.unavailable)
        }
    }

    @Test
    fun theUnavailableReasonSurvivesAnEncodeDecodeRoundTrip() {
        val tools = listOf(CatalogTool("web_search", "Search", "", Risk.LOW, "mac", null, "no_search_backend"))

        assertEquals(tools, ToolCatalogCodec.decode(ToolCatalogCodec.encode(tools)))
    }

    @Test
    fun decodesEveryEntryAndTreatsAnUnknownRiskAsHigh() =
        runBlocking {
            val tools = TunnelingToolCatalogClient(FakeConnector(response("200 OK", body)), MacPeer(MAC)).catalog()

            assertEquals(listOf("send_sms", "web_search", "odd"), tools.map { it.name })
            assertEquals(
                CatalogTool("send_sms", "Send SMS", "Text someone.", Risk.HIGH, "phone", "sms"),
                tools[0],
            )
            assertEquals(CatalogTool("web_search", "Search the web", "Look it up.", Risk.LOW, "mac", null), tools[1])
            assertEquals(Risk.HIGH, tools[2].risk)
        }

    @Test
    fun sendsTheHandshakeAndTargetsTheToolsEndpoint() =
        runBlocking {
            val connector = FakeConnector(response("200 OK", body))
            TunnelingToolCatalogClient(connector, MacPeer(MAC)).catalog()

            val sent = connector.sent.toByteArray().decodeToString()
            assertTrue(sent.contains("\"method\":\"hello\""))
            assertTrue(sent.contains("\"method\":\"tunnel.open\"") && sent.contains(MAC))
            assertTrue(sent.contains("GET /v1/tools "))
        }

    @Test
    fun aFailureStatusThrows() {
        val client = TunnelingToolCatalogClient(FakeConnector(response("503 Service Unavailable", "{}")), MacPeer(MAC))

        assertThrows(IllegalStateException::class.java) { runBlocking { client.catalog() } }
    }

    /** An input that blocks like a socket read with no data and fails only once closed. */
    private class SilentPeerInput : InputStream() {
        private val closed = CountDownLatch(1)

        override fun read(): Int {
            closed.await()
            throw IOException("socket closed")
        }

        override fun close() = closed.countDown()
    }

    @Test
    fun aMacThatNeverAnswersFailsAfterTheDeadlineAndClosesTheConnection() {
        // The tunnel opens and nothing ever comes back: the read must give up on the deadline,
        // through the same IllegalStateException an unreachable Mac raises, rather than leave
        // the Tools screen spinning. Closing is what ends a blocking read.
        val input = SilentPeerInput()
        var closed = false
        val connector =
            SidecarConnector {
                DuplexStream(input, ByteArrayOutputStream()) {
                    closed = true
                    input.close()
                }
            }
        val client = TunnelingToolCatalogClient(connector, MacPeer(MAC), timeoutMillis = 200)

        val started = System.nanoTime()
        assertThrows(IllegalStateException::class.java) { runBlocking { client.catalog() } }
        val elapsedMillis = (System.nanoTime() - started) / 1_000_000

        assertTrue("the read must end near the deadline, took $elapsedMillis ms", elapsedMillis < 5_000)
        assertTrue("the stalled connection must be closed", closed)
    }

    @Test
    fun theCatalogDeadlineMatchesTheLinkProbe() {
        assertEquals(15_000L, TunnelingToolCatalogClient.DEFAULT_TIMEOUT_MILLIS)
    }

    @Test
    fun anUnpairedPhoneHasNoCatalog() {
        assertThrows(IllegalStateException::class.java) { runBlocking { UnpairedToolCatalogClient.catalog() } }
    }

    @Test
    fun theCacheRoundTripsTheCatalog() =
        runBlocking {
            val tools = listOf(CatalogTool("web_search", "Search the web", "Look it up.", Risk.LOW, "mac", null))
            val cache = InMemoryToolCatalogCache()

            cache.write(tools)

            assertEquals(tools, cache.read())
        }
}
