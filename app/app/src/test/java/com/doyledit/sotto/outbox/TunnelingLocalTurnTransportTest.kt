// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.outbox

import com.doyledit.sotto.transport.BlockingDuplex
import com.doyledit.sotto.transport.MacPeer
import com.doyledit.sotto.transport.SidecarConnector
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.TimeoutCancellationException
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

private const val MAC = "5660d5c84571639dddf3f692262f183f0842ab0c36f246bf1deaecec7d8bf7de"
private const val HELLO_OK = """{"id":"1","ok":true,"result":{"protocol_version":1}}"""
private const val TUNNEL_OK = """{"id":"2","ok":true,"result":{"direct":true,"relay_url":null}}"""
private const val TEST_TIMEOUT_MS = 20_000L
private const val DEADLINE_MS = 300L

class TunnelingLocalTurnTransportTest {
    private fun transport(
        connection: BlockingDuplex,
        peer: MacPeer? = MacPeer(MAC),
    ) = TunnelingLocalTurnTransport(SidecarConnector { connection.stream() }, { peer }, Dispatchers.IO)

    private fun script(http: String) = (HELLO_OK + "\n" + TUNNEL_OK + "\n" + http).toByteArray()

    private val request =
        LocalTurnRequest(mapOf("X-Sotto-Chat-Id" to "c1", "X-Sotto-Origin" to "wake"), """{"turn_id":"t"}""")

    @Test(timeout = TEST_TIMEOUT_MS)
    fun postsToTheRouteWithTheRoutingHeadersAndReturnsTheAnswer() {
        val connection =
            BlockingDuplex(
                script("HTTP/1.1 201 Created\r\nConnection: close\r\n\r\n{\"chat_id\":\"c1\"}"),
                eofAfterScript = true,
            )

        val reply = runBlocking { transport(connection).post(request) }

        assertEquals(201, reply.status)
        assertEquals("{\"chat_id\":\"c1\"}", reply.body)
        val wire = connection.written.toString()
        assertTrue(wire, wire.contains("POST /v1/local-turns HTTP/1.1"))
        assertTrue(wire, wire.contains("X-Sotto-Chat-Id: c1\r\n"))
        assertTrue(wire, wire.contains("X-Sotto-Origin: wake\r\n"))
        assertTrue(wire, wire.endsWith("""{"turn_id":"t"}"""))
        assertEquals(1, connection.closeCalls.get())
    }

    @Test(timeout = TEST_TIMEOUT_MS)
    fun aCancelledPostClosesTheConnectionOnce() {
        // The Mac answered the headers and went silent: the body read blocks until the socket closes.
        val connection = BlockingDuplex(script("HTTP/1.1 201 Created\r\nConnection: close\r\n\r\npartial"))

        assertThrows(TimeoutCancellationException::class.java) {
            runBlocking { withTimeout(DEADLINE_MS) { transport(connection).post(request) } }
        }

        assertEquals(1, connection.closeCalls.get())
    }

    @Test(timeout = TEST_TIMEOUT_MS)
    fun anUnpairedPhoneFailsTheSendWithoutDialing() {
        val connection = BlockingDuplex()
        assertThrows(IllegalStateException::class.java) {
            runBlocking { transport(connection, peer = null).post(request) }
        }
        assertEquals(0, connection.closeCalls.get())
    }

    @Test(timeout = TEST_TIMEOUT_MS)
    fun aRecordForAnotherMacIsNotSentAndDialsNothing() {
        val connection = BlockingDuplex()
        val forOther = LocalTurnRequest(request.headers, request.body, peer = "another-mac")
        assertThrows(IllegalStateException::class.java) { runBlocking { transport(connection).post(forOther) } }
        assertEquals(0, connection.closeCalls.get())
    }

    @Test(timeout = TEST_TIMEOUT_MS)
    fun aRecordForThePairedMacIsSent() {
        val connection =
            BlockingDuplex(script("HTTP/1.1 201 Created\r\nConnection: close\r\n\r\n{}"), eofAfterScript = true)
        val forMac = LocalTurnRequest(request.headers, request.body, peer = MAC)
        assertEquals(201, runBlocking { transport(connection).post(forMac) }.status)
    }

    @Test(timeout = TEST_TIMEOUT_MS)
    fun aReplyWithNoStatusLineIsAFailureNotAnAnswer() {
        val connection = BlockingDuplex(script(""), eofAfterScript = true)
        assertThrows(IllegalStateException::class.java) { runBlocking { transport(connection).post(request) } }
    }
}
