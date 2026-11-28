// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.sync

import com.doyledit.sotto.transport.DuplexStream
import com.doyledit.sotto.transport.MacPeer
import com.doyledit.sotto.transport.SidecarConnector
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream

private const val MAC = "5660d5c84571639dddf3f692262f183f0842ab0c36f246bf1deaecec7d8bf7de"
private const val PHONE = "9a1b2c3d4e5f60718293a4b5c6d7e8f90a1b2c3d4e5f60718293a4b5c6d7e8f9"
private const val HELLO_OK =
    """{"id":"1","ok":true,"result":{"protocol_version":1,"role":"dial",""" +
        """"node_id":"$PHONE","sidecar_version":"0.1.0","tcp_port":0}}"""
private const val TUNNEL_OK = """{"id":"2","ok":true,"result":{"direct":true,"relay_url":null}}"""

/**
 * The sync dialer's handshake with the local sidecar (docs/specs/sync.md section 2,
 * transport spec 2.6). It is driven against an in-memory connector replaying exactly what a
 * real sidecar answers, so no sidecar, socket, or network is involved.
 */
class SidecarSyncStreamClientTest {
    private class FakeConnector(private val serverBytes: ByteArray) : SidecarConnector {
        val sent = ByteArrayOutputStream()
        var closed = false

        override suspend fun open() = DuplexStream(ByteArrayInputStream(serverBytes), sent) { closed = true }
    }

    @Test
    fun `it greets the sidecar and dials the Mac on the sync ALPN`() =
        runBlocking {
            val connector = FakeConnector((HELLO_OK + "\n" + TUNNEL_OK + "\n").toByteArray())

            val stream = SidecarSyncStreamClient(connector, macPeer = { MacPeer(MAC) }).open()

            val lines = connector.sent.toByteArray().decodeToString().trim().lines()
            assertEquals("hello", method(lines[0]))
            assertEquals("tunnel.open", method(lines[1]))
            val params = Json.parseToJsonElement(lines[1]).jsonObject["params"]?.jsonObject
            assertEquals(MAC, params?.get("node_id")?.jsonPrimitive?.content)
            assertEquals(SYNC_ALPN, params?.get("alpn")?.jsonPrimitive?.content)
            // The phone's own endpoint id becomes its device_id and LWW tiebreaker.
            assertEquals(PHONE, stream.deviceId)
        }

    @Test
    fun `an unpaired phone does not dial at all`() {
        val connector = FakeConnector(ByteArray(0))

        val failure =
            assertThrows(SyncStreamException::class.java) {
                runBlocking { SidecarSyncStreamClient(connector, macPeer = { null }).open() }
            }

        assertTrue(failure.message!!, failure.message!!.contains("no Mac is paired"))
        assertEquals(0, connector.sent.size())
    }

    @Test
    fun `a refused tunnel surfaces the sidecar's message and closes the connection`() {
        val refused = """{"id":"2","ok":false,"error":{"code":"dial_timeout","message":"the Mac did not answer"}}"""
        val connector = FakeConnector((HELLO_OK + "\n" + refused + "\n").toByteArray())

        val failure =
            assertThrows(SyncStreamException::class.java) {
                runBlocking { SidecarSyncStreamClient(connector, macPeer = { MacPeer(MAC) }).open() }
            }

        assertEquals("the Mac did not answer", failure.message)
        // The engine re-dials forever, so a refused handshake that leaked its socket would
        // burn one file descriptor per retry for as long as the Mac is unreachable.
        assertTrue("the refused connection must be closed", connector.closed)
    }

    @Test
    fun `a sidecar that reports no endpoint id closes the connection too`() {
        val anonymous = """{"id":"1","ok":true,"result":{"protocol_version":1,"role":"dial","tcp_port":0}}"""
        val connector = FakeConnector((anonymous + "\n").toByteArray())

        assertThrows(SyncStreamException::class.java) {
            runBlocking { SidecarSyncStreamClient(connector, macPeer = { MacPeer(MAC) }).open() }
        }

        assertTrue(connector.closed)
    }

    @Test
    fun `a successful greet reports the endpoint id for later local writes`() =
        runBlocking {
            val connector = FakeConnector((HELLO_OK + "\n" + TUNNEL_OK + "\n").toByteArray())
            var reported: String? = null

            SidecarSyncStreamClient(connector, macPeer = { MacPeer(MAC) }, onDeviceId = { reported = it }).open()

            assertEquals(PHONE, reported)
        }

    private fun method(line: String): String? =
        Json
            .parseToJsonElement(line)
            .jsonObject["method"]
            ?.jsonPrimitive
            ?.content

    @Test
    fun `an unpaired phone and a refused tunnel carry a fixed sidecar code`() {
        val unpaired =
            assertThrows(SyncStreamException::class.java) {
                runBlocking { SidecarSyncStreamClient(FakeConnector(ByteArray(0)), macPeer = { null }).open() }
            }
        assertEquals("not_paired", unpaired.code)

        val refused = """{"id":"2","ok":false,"error":{"code":"dial_failed","message":"no route"}}"""
        val connector = FakeConnector((HELLO_OK + "\n" + refused + "\n").toByteArray())
        val failure =
            assertThrows(SyncStreamException::class.java) {
                runBlocking { SidecarSyncStreamClient(connector, macPeer = { MacPeer(MAC) }).open() }
            }
        assertEquals("dial_failed", failure.code)
    }
}
