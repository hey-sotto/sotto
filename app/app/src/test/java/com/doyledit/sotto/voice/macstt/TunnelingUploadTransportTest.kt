// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.macstt

import com.doyledit.sotto.transport.BlockingDuplex
import com.doyledit.sotto.transport.MacPeer
import com.doyledit.sotto.transport.SidecarConnector
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.TimeoutCancellationException
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

private const val MAC = "5660d5c84571639dddf3f692262f183f0842ab0c36f246bf1deaecec7d8bf7de"
private const val HELLO_OK = """{"id":"1","ok":true,"result":{"protocol_version":1}}"""
private const val TUNNEL_OK = """{"id":"2","ok":true,"result":{"direct":true,"relay_url":null}}"""
private const val TEST_TIMEOUT_MS = 20_000L
private const val DEADLINE_MS = 300L

class TunnelingUploadTransportTest {
    private var now = 0L

    private fun transport(
        connection: BlockingDuplex,
        peer: MacPeer? = MacPeer(MAC),
    ) = TunnelingUploadTransport(
        SidecarConnector { connection.stream() },
        { peer },
        Dispatchers.IO,
        clock = { now.also { now += 15 } },
    )

    private fun script(http: String) = (HELLO_OK + "\n" + TUNNEL_OK + "\n" + http).toByteArray()

    private val ok = "HTTP/1.1 200 OK\r\nContent-Length: 17\r\nConnection: close\r\n\r\n{\"text\":\"hi you\"}"

    @Test(timeout = TEST_TIMEOUT_MS)
    fun theRequestHeadIsAChunkedPostWithTheContentTypeAndNoLength() {
        val connection = BlockingDuplex(script(ok), eofAfterScript = true)
        runBlocking { transport(connection).open("audio/ogg; codecs=opus") }
        val wire = connection.written.toString()
        val path = "/v1/audio/transcriptions?language=en&response_format=verbose_json"
        assertTrue(wire, wire.contains("POST $path HTTP/1.1\r\n"))
        assertTrue(wire, wire.contains("Content-Type: audio/ogg; codecs=opus\r\n"))
        assertTrue(wire, wire.contains("Transfer-Encoding: chunked\r\n"))
        assertTrue(wire, wire.contains("Connection: close\r\n\r\n"))
        assertTrue(wire, !wire.contains("Content-Length"))
    }

    @Test(timeout = TEST_TIMEOUT_MS)
    fun eachWriteIsOneHttpChunkWithAHexSize() {
        val connection = BlockingDuplex(script(ok), eofAfterScript = true)
        runBlocking {
            val stream = transport(connection).open("x")
            stream.write(ByteArray(26) { 'a'.code.toByte() })
            stream.write(byteArrayOf(1, 2, 3))
        }
        val wire = connection.written.toString(Charsets.ISO_8859_1)
        assertTrue(wire, wire.endsWith("1a\r\n" + "a".repeat(26) + "\r\n" + "3\r\n\u0001\u0002\u0003\r\n"))
    }

    @Test(timeout = TEST_TIMEOUT_MS)
    fun finishEndsTheBodyReadsTheAnswerAndClosesTheConnection() {
        val connection = BlockingDuplex(script(ok), eofAfterScript = true)
        val reply =
            runBlocking {
                val stream = transport(connection).open("x")
                stream.write(byteArrayOf(9))
                stream.finish()
            }
        assertEquals(200, reply.status)
        assertEquals("{\"text\":\"hi you\"}", reply.body)
        assertTrue(connection.written.toString(Charsets.ISO_8859_1).endsWith("1\r\n\u0009\r\n0\r\n\r\n"))
        assertEquals(1, connection.closeCalls.get())
    }

    @Test(timeout = TEST_TIMEOUT_MS)
    fun aChunkedAnswerIsDechunked() {
        val body = "{\"text\":\"ok\"}"
        val head = "HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
        val http = head + "${body.length.toString(16)}\r\n$body\r\n0\r\n\r\n"
        val connection = BlockingDuplex(script(http), eofAfterScript = true)
        val reply = runBlocking { transport(connection).open("x").finish() }
        assertEquals(body, reply.body)
    }

    @Test(timeout = TEST_TIMEOUT_MS)
    fun a503IsReturnedAsAReply() {
        val busy = "HTTP/1.1 503 Service Unavailable\r\nRetry-After: 5\r\nContent-Length: 0\r\n\r\n"
        val connection = BlockingDuplex(script(busy), eofAfterScript = true)
        assertEquals(503, runBlocking { transport(connection).open("x").finish() }.status)
    }

    @Test(timeout = TEST_TIMEOUT_MS)
    fun anAnswerWithNoStatusLineIsMarkedUnanswered() {
        val connection = BlockingDuplex(script(""), eofAfterScript = true)
        assertEquals(UploadReply.NO_STATUS, runBlocking { transport(connection).open("x").finish() }.status)
    }

    @Test(timeout = TEST_TIMEOUT_MS)
    fun abortClosesTheConnectionWithoutEndingTheBody() {
        val connection = BlockingDuplex(script(ok), eofAfterScript = true)
        runBlocking {
            val stream = transport(connection).open("x")
            stream.write(byteArrayOf(1))
            stream.abort()
        }
        assertEquals(1, connection.closeCalls.get())
        assertTrue(!connection.written.toString(Charsets.ISO_8859_1).endsWith("0\r\n\r\n"))
    }

    @Test(timeout = TEST_TIMEOUT_MS)
    fun aCancelledFinishClosesTheConnectionOnce() {
        val connection = BlockingDuplex(script("HTTP/1.1 200 OK\r\nConnection: close\r\n\r\npartial"))
        assertThrows(TimeoutCancellationException::class.java) {
            runBlocking {
                val stream = transport(connection).open("x")
                withTimeout(DEADLINE_MS) { stream.finish() }
            }
        }
        assertEquals(1, connection.closeCalls.get())
    }

    @Test(timeout = TEST_TIMEOUT_MS)
    fun anUnpairedPhoneDialsNothing() {
        val connection = BlockingDuplex()
        assertThrows(IllegalStateException::class.java) { runBlocking { transport(connection, peer = null).open("x") } }
        assertEquals(0, connection.closeCalls.get())
    }

    @Test(timeout = TEST_TIMEOUT_MS)
    fun aFailedHandshakeClosesTheConnectionAndLeavesNoSetupTime() {
        val connection =
            BlockingDuplex(
                (HELLO_OK + "\n" + """{"id":"2","ok":false,"error":{"code":"dial_timeout"}}""" + "\n").toByteArray(),
                eofAfterScript = true,
            )
        val transport = transport(connection)
        assertThrows(IllegalStateException::class.java) { runBlocking { transport.open("x") } }
        assertEquals(1, connection.closeCalls.get())
        assertNull(transport.lastSetupMillis)
    }

    @Test(timeout = TEST_TIMEOUT_MS)
    fun theSetupTimeIsTheHandshakeDuration() {
        val connection = BlockingDuplex(script(ok), eofAfterScript = true)
        val transport = transport(connection)
        assertNull(transport.lastSetupMillis)
        runBlocking { transport.open("x") }
        assertEquals(15L, transport.lastSetupMillis)
    }

    @Test(timeout = TEST_TIMEOUT_MS)
    fun theResponseLatencyRunsFromTheEndOfTheBodyToTheFirstResponseByte() {
        val connection = BlockingDuplex(script(ok), eofAfterScript = true)
        val reply = runBlocking { transport(connection).open("x").finish() }
        // The fake clock steps 15 ms per read: the end of the body and the first byte are one step apart.
        assertEquals(15L, reply.responseLatencyMillis)
    }

    @Test(timeout = TEST_TIMEOUT_MS)
    fun anUnansweredUploadHasNoResponseLatency() {
        val connection = BlockingDuplex(script(""), eofAfterScript = true)
        val reply = runBlocking { transport(connection).open("x").finish() }
        assertNull(reply.responseLatencyMillis)
    }

    @Test(timeout = TEST_TIMEOUT_MS)
    fun aChunkSizeLineWithAnExtensionIsDechunked() {
        val body = "{\"text\":\"ok\"}"
        val head = "HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
        val http = head + "${body.length.toString(16)};ext=v\r\n$body\r\n0\r\n\r\n"
        val connection = BlockingDuplex(script(http), eofAfterScript = true)
        val reply = runBlocking { transport(connection).open("x").finish() }
        assertEquals(body, reply.body)
    }
}
