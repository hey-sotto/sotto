// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import com.doyledit.sotto.transport.BlockingDuplex
import com.doyledit.sotto.transport.MacPeer
import com.doyledit.sotto.transport.SidecarConnector
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.TimeoutCancellationException
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import kotlinx.serialization.json.Json
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

private const val MAC = "5660d5c84571639dddf3f692262f183f0842ab0c36f246bf1deaecec7d8bf7de"
private const val HELLO_OK = """{"id":"1","ok":true,"result":{"protocol_version":1}}"""
private const val TUNNEL_OK = """{"id":"2","ok":true,"result":{"direct":true,"relay_url":null}}"""
private const val DEADLINE_MS = 300L
private const val SLOW_MS = 5_000L
private const val TEST_TIMEOUT_MS = 20_000L

/** A coroutine deadline around [SidecarHttpExchange.send] must bound a read on a half-open link. */
class SidecarHttpExchangeCancellationTest {
    private fun exchange(connection: BlockingDuplex) =
        SidecarHttpExchange(
            SidecarConnector { connection.stream() },
            MacPeer(MAC),
            Dispatchers.IO,
            Json,
        )

    private fun script(http: String) = (HELLO_OK + "\n" + TUNNEL_OK + "\n" + http).toByteArray()

    @Test(timeout = TEST_TIMEOUT_MS)
    fun deadlineClosesTheSocketWhenTheBodyReadStalls() {
        // The Mac sent a status line and headers, then went silent: readText blocks forever.
        val connection = BlockingDuplex(script("HTTP/1.1 200 OK\r\nConnection: close\r\n\r\npartial"))
        val started = System.nanoTime()

        assertThrows(TimeoutCancellationException::class.java) {
            runBlocking { withTimeout(DEADLINE_MS) { exchange(connection).send("GET", "/v1/chats", null) } }
        }

        val elapsedMs = (System.nanoTime() - started) / NANOS_PER_MS
        assertTrue("returned in $elapsedMs ms", elapsedMs < SLOW_MS)
        assertEquals(1, connection.closeCalls.get())
    }

    @Test(timeout = TEST_TIMEOUT_MS)
    fun deadlineClosesTheSocketWhenTheHandshakeStalls() {
        val connection = BlockingDuplex()

        assertThrows(TimeoutCancellationException::class.java) {
            runBlocking { withTimeout(DEADLINE_MS) { exchange(connection).send("GET", "/v1/chats", null) } }
        }

        assertEquals(1, connection.closeCalls.get())
    }

    @Test(timeout = TEST_TIMEOUT_MS)
    fun aNormalReadCompletesAndClosesOnce() {
        // The Mac closes after the body, so the read ends by itself. Model that with a closing server.
        val connection = BlockingDuplex(script("HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n{}"), eofAfterScript = true)

        val response = runBlocking { exchange(connection).send("GET", "/v1/chats", null) }

        assertEquals(200, response.code)
        assertEquals("{}", response.body)
        assertEquals(1, connection.closeCalls.get())
    }

    private companion object {
        const val NANOS_PER_MS = 1_000_000L
    }
}
