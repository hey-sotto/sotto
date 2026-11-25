// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.transport

import com.doyledit.sotto.chat.StreamEvent
import com.doyledit.sotto.chat.TunnelingChatCompletionsClient
import com.doyledit.sotto.sync.FramedSyncStream
import com.doyledit.sotto.tools.control.FramedControlStream
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.TimeoutCancellationException
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertThrows
import org.junit.Test

private const val MAC = "5660d5c84571639dddf3f692262f183f0842ab0c36f246bf1deaecec7d8bf7de"
private const val HELLO_OK = """{"id":"1","ok":true,"result":{"protocol_version":1}}"""
private const val TUNNEL_OK = """{"id":"2","ok":true,"result":{"direct":true,"relay_url":null}}"""
private const val DEADLINE_MS = 300L
private const val TEST_TIMEOUT_MS = 20_000L

/** Every blocking tunnel read that a coroutine deadline is expected to bound closes its socket. */
class CancellationClosesSocketTest {
    @Test(timeout = TEST_TIMEOUT_MS)
    fun closeIsIdempotent() {
        val connection = BlockingDuplex()
        val stream = connection.stream()
        stream.close()
        stream.close()
        assertEquals(1, connection.closeCalls.get())
    }

    @Test(timeout = TEST_TIMEOUT_MS)
    fun aBlockedSseStreamIsClosedByItsDeadline() {
        // The stream is open (200, headers) and then the link goes half-open mid-reply.
        val http = "HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n\r\n"
        val connection = BlockingDuplex((HELLO_OK + "\n" + TUNNEL_OK + "\n" + http).toByteArray())
        val client =
            TunnelingChatCompletionsClient(
                SidecarConnector { connection.stream() },
                MacPeer(MAC),
                ioDispatcher = Dispatchers.IO,
            )

        assertThrows(TimeoutCancellationException::class.java) {
            runBlocking { withTimeout(DEADLINE_MS) { client.stream(emptyList(), false, null, null).toList() } }
        }

        assertEquals(1, connection.closeCalls.get())
    }

    @Test(timeout = TEST_TIMEOUT_MS)
    fun aCancelledSseStreamIsNotReportedAsAFailedTurn() {
        val connection = BlockingDuplex((HELLO_OK + "\n" + TUNNEL_OK + "\n").toByteArray())
        val client = TunnelingChatCompletionsClient(SidecarConnector { connection.stream() }, MacPeer(MAC))
        val seen = mutableListOf<StreamEvent>()

        assertThrows(TimeoutCancellationException::class.java) {
            runBlocking {
                withTimeout(DEADLINE_MS) { client.stream(emptyList(), false, null, null).collect { seen += it } }
            }
        }

        assertFalse(seen.any { it is StreamEvent.Failed })
    }

    @Test(timeout = TEST_TIMEOUT_MS)
    fun aCancelledSyncReceiveClosesTheStream() {
        val connection = BlockingDuplex()
        val stream = FramedSyncStream("device", connection.stream())

        assertThrows(TimeoutCancellationException::class.java) {
            runBlocking { withTimeout(DEADLINE_MS) { stream.receive() } }
        }

        assertEquals(1, connection.closeCalls.get())
    }

    @Test(timeout = TEST_TIMEOUT_MS)
    fun aCancelledControlReceiveClosesTheStream() {
        val connection = BlockingDuplex()
        val stream = FramedControlStream(connection.stream())

        assertThrows(TimeoutCancellationException::class.java) {
            runBlocking { withTimeout(DEADLINE_MS) { stream.receive() } }
        }

        assertEquals(1, connection.closeCalls.get())
    }

    @Test(timeout = TEST_TIMEOUT_MS)
    fun aFinishedReceiveLeavesTheStreamOpen() {
        val frame = byteArrayOf(0, 0, 0, 2, '{'.code.toByte(), '}'.code.toByte())
        val connection = BlockingDuplex(frame)
        val stream = FramedSyncStream("device", connection.stream())

        runBlocking { stream.receive() }

        assertEquals(0, connection.closeCalls.get())
    }
}
