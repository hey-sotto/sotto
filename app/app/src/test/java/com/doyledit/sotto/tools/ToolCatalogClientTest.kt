// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import com.doyledit.sotto.tools.control.Risk
import com.doyledit.sotto.transport.DuplexStream
import com.doyledit.sotto.transport.MacPeer
import com.doyledit.sotto.transport.SidecarConnector
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream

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
