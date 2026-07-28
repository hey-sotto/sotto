// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.transport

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
private const val TUNNEL_ERR =
    """{"id":"2","ok":false,"error":{"code":"dial_timeout","message":"dial deadline exceeded"}}"""

/**
 * Covers the data-plane handshake and HTTP framing every tunneling client shares
 * (docs/specs/transport.md sections 2.2 and 2.5): the `hello` + `tunnel.open` control
 * exchange that flips a sidecar connection to raw passthrough, and the response status
 * read that bounds the HTTP reply. Driven against in-memory streams, so no sidecar,
 * socket, or network is needed.
 */
class SidecarDataPlaneTest {
    private fun reader(text: String) = ByteArrayInputStream(text.toByteArray()).bufferedReader()

    private fun dataPlane() = SidecarDataPlane(MacPeer(MAC))

    @Test
    fun handshakeSendsHelloThenDialsTheMac() {
        val sent = ByteArrayOutputStream()

        dataPlane().handshake(reader(HELLO_OK + "\n" + TUNNEL_OK + "\n"), sent)

        val lines = sent.toByteArray().decodeToString().trim().lines()
        assertEquals("one control line per request", 2, lines.size)
        assertTrue("greets the sidecar first", lines[0].contains("\"method\":\"hello\""))
        assertTrue("then opens the tunnel", lines[1].contains("\"method\":\"tunnel.open\""))
        assertTrue("dials the paired Mac", lines[1].contains(MAC))
        assertTrue("presents the data-plane ALPN", lines[1].contains(TunnelRequest.DATA_ALPN))
    }

    @Test
    fun handshakeThrowsWhenTheTunnelCannotOpen() {
        assertThrows(IllegalStateException::class.java) {
            dataPlane().handshake(reader(HELLO_OK + "\n" + TUNNEL_ERR + "\n"), ByteArrayOutputStream())
        }
    }

    @Test
    fun requireSuccessDrainsHeadersAndLeavesTheBody() {
        val response = "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n{\"ok\":1}"
        val reader = reader(response)

        dataPlane().requireSuccess(reader, "the catalog read")

        assertEquals("the body is next after the header drain", "{\"ok\":1}", reader.readText())
    }

    @Test
    fun requireSuccessThrowsOnANonSuccessStatus() {
        val reader = reader("HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")

        val failure =
            assertThrows(IllegalStateException::class.java) {
                dataPlane().requireSuccess(reader, "the catalog read")
            }

        assertTrue("names the rejected action", failure.message!!.contains("the catalog read"))
        assertTrue("carries the status", failure.message!!.contains("502"))
    }

    @Test
    fun requireSuccessThrowsWhenTheStreamCarriesNoStatusLine() {
        assertThrows(IllegalStateException::class.java) {
            dataPlane().requireSuccess(reader(""), "the catalog read")
        }
    }

    @Test
    fun requestsCarryTheSottoHostAndBoundedBodies() {
        val get = SidecarDataPlane.get("/v1/models")
        assertTrue(get.startsWith("GET /v1/models HTTP/1.1\r\n"))
        assertTrue("bounds the reply so the reader terminates", get.contains("Connection: close"))

        val body = """{"model":"gemma4:26b"}"""
        val post = SidecarDataPlane.post("/v1/models/pull", body)
        assertTrue(post.startsWith("POST /v1/models/pull HTTP/1.1\r\n"))
        assertTrue("declares the byte length", post.contains("Content-Length: ${body.toByteArray().size}"))
        assertTrue("ends with the body", post.endsWith("\r\n\r\n$body"))
    }
}
