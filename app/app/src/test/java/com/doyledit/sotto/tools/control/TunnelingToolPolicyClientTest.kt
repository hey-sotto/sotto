// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools.control

import com.doyledit.sotto.transport.DuplexStream
import com.doyledit.sotto.transport.MacPeer
import com.doyledit.sotto.transport.SidecarConnector
import kotlinx.coroutines.runBlocking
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
 * The production write-through speaks the same transport the chat client does: over one
 * duplex connection it sends the `hello` and `tunnel.open` control frames, then an HTTP
 * PUT to /v1/tools/policy. These drive it against an in-memory [SidecarConnector] that
 * replays exactly what a real sidecar returns, so no sidecar, socket, or network is used.
 */
class TunnelingToolPolicyClientTest {
    private class FakeConnector(private val serverBytes: ByteArray) : SidecarConnector {
        val sent = ByteArrayOutputStream()

        override suspend fun open() = DuplexStream(ByteArrayInputStream(serverBytes), sent)
    }

    private fun httpResponse(status: String): String =
        buildString {
            append("HTTP/1.1 $status\r\n")
            append("Content-Type: application/json\r\n")
            append("Content-Length: 2\r\n")
            append("Connection: close\r\n\r\n")
            append("{}")
        }

    private fun server(http: String): ByteArray = (HELLO_OK + "\n" + TUNNEL_OK + "\n" + http).toByteArray()

    @Test
    fun putsTheToggleThroughTheTunnel() =
        runBlocking {
            val connector = FakeConnector(server(httpResponse("200 OK")))
            val client = TunnelingToolPolicyClient(connector, MacPeer(MAC), now = { 1000.0 })

            client.write("send_sms", true)

            val request = connector.sent.toByteArray().decodeToString()
            assertTrue(request, request.contains("PUT /v1/tools/policy HTTP/1.1"))
            assertTrue(request, request.contains("\"tool_name\":\"send_sms\""))
            assertTrue(request, request.contains("\"enabled\":true"))
            assertTrue(request, request.contains("\"updated_at\":1000"))
        }

    @Test
    fun throwsWhenTheMacRejectsTheWrite() {
        val connector = FakeConnector(server(httpResponse("422 Unprocessable Entity")))
        val client = TunnelingToolPolicyClient(connector, MacPeer(MAC))

        assertThrows(IllegalStateException::class.java) {
            runBlocking { client.write("not_a_real_tool", true) }
        }
    }

    @Test
    fun throwsWhenTheTunnelCannotOpen() {
        val tunnelErr = """{"id":"2","ok":false,"error":{"code":"dial_timeout","message":"x"}}"""
        val connector = FakeConnector((HELLO_OK + "\n" + tunnelErr + "\n").toByteArray())
        val client = TunnelingToolPolicyClient(connector, MacPeer(MAC))

        assertThrows(IllegalStateException::class.java) {
            runBlocking { client.write("send_sms", false) }
        }
    }
}
