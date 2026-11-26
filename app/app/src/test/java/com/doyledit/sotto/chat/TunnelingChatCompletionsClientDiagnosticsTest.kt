// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import com.doyledit.sotto.diagnostics.FakeDeviceContext
import com.doyledit.sotto.diagnostics.LinkEventCollapser
import com.doyledit.sotto.diagnostics.LinkFailure
import com.doyledit.sotto.diagnostics.LinkPlane
import com.doyledit.sotto.diagnostics.RecordingDiagnosticsLog
import com.doyledit.sotto.transport.DuplexStream
import com.doyledit.sotto.transport.MacPeer
import com.doyledit.sotto.transport.SidecarConnector
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
import java.io.IOException
import java.io.InputStream
import java.util.concurrent.CancellationException

private const val SSE_MAC = "5660d5c84571639dddf3f692262f183f0842ab0c36f246bf1deaecec7d8bf7de"
private const val SSE_HELLO =
    """{"id":"1","ok":true,"result":{"protocol_version":1,"role":"dial","node_id":"$SSE_MAC"}}"""
private const val SSE_TUNNEL_OK = """{"id":"2","ok":true,"result":{"direct":true,"relay_url":null}}"""

/** Each distinct failure site of the chat stream lands in the log as a fixed class (issue #464). */
class TunnelingChatCompletionsClientDiagnosticsTest {
    private var now = 0L
    private val log = RecordingDiagnosticsLog()
    private val collapser =
        LinkEventCollapser(log, LinkPlane.DATA, FakeDeviceContext, clock = { now })

    private class Connector(private val server: String?, private val input: InputStream? = null) : SidecarConnector {
        override suspend fun open(): DuplexStream {
            val text = server ?: throw IOException("secret socket detail Alice")
            return DuplexStream(input ?: ByteArrayInputStream(text.toByteArray()), ByteArrayOutputStream())
        }
    }

    /** Serves [bytes], then runs [atEnd] (which moves the test clock) and ends or resets. */
    private class ScriptedInput(
        private val bytes: ByteArray,
        private val atEnd: () -> Unit,
        private val reset: Boolean,
    ) : InputStream() {
        private var at = 0

        override fun read(): Int = if (at < bytes.size) bytes[at++].toInt() and 0xff else end()

        override fun read(
            b: ByteArray,
            off: Int,
            len: Int,
        ): Int {
            if (at >= bytes.size) return end()
            val n = minOf(len, bytes.size - at)
            System.arraycopy(bytes, at, b, off, n)
            at += n
            return n
        }

        private fun end(): Int {
            atEnd()
            if (reset) throw IOException("connection reset secret Alice")
            return -1
        }
    }

    private fun run(
        server: String?,
        input: InputStream? = null,
    ): List<StreamEvent> =
        runBlocking {
            TunnelingChatCompletionsClient(
                Connector(server, input),
                MacPeer(SSE_MAC),
                linkEvents = collapser,
                clock = { now },
            )
                .stream(listOf(ChatMessage(Role.User, "hello Alice")))
                .toList()
                .also { collapser.flush() }
        }

    private fun head(status: String) = "HTTP/1.1 $status\r\nContent-Type: text/event-stream\r\n\r\n"

    @Test
    fun aRefusedTunnelRecordsTheSidecarCodeClass() {
        val refused = """{"id":"2","ok":false,"error":{"code":"dial_timeout","message":"Alice's Mac"}}"""
        run(SSE_HELLO + "\n" + refused + "\n")
        assertEquals(LinkFailure.TIMEOUT, log.links.single().failure)
        assertTrue(log.events.none { it.toString().contains("Alice") })
    }

    @Test
    fun aMacThatSendsNoStatusLineIsDropped() {
        run(SSE_HELLO + "\n" + SSE_TUNNEL_OK + "\n")
        assertEquals(LinkFailure.DROPPED, log.links.single().failure)
    }

    @Test
    fun aStreamThatEndsBeforeDoneIsDroppedWithItsLifetime() {
        val body = head("200 OK") + """data: {"choices":[{"delta":{"content":"Hi"}}]}""" + "\n\n"
        val text = SSE_HELLO + "\n" + SSE_TUNNEL_OK + "\n" + body
        run(text, ScriptedInput(text.toByteArray(), { now += 8_000L }, reset = false))
        val drop = log.links.single()
        assertEquals(LinkFailure.DROPPED, drop.failure)
        assertEquals(8_000L, drop.durationMillis)
    }

    @Test
    fun aMidStreamResetIsDroppedWithItsLifetimeAndStillEmitsFailed() {
        val text = SSE_HELLO + "\n" + SSE_TUNNEL_OK + "\n" + head("200 OK")
        val events = run(text, ScriptedInput(text.toByteArray(), { now += 8_000L }, reset = true))
        val drop = log.links.single()
        assertEquals(LinkFailure.DROPPED, drop.failure)
        assertEquals(8_000L, drop.durationMillis)
        val failed = events.last() as StreamEvent.Failed
        assertEquals(TunnelingChatCompletionsClient.MAC_UNREACHABLE, failed.code)
    }

    @Test
    fun aStrayCancellationExceptionStillEmitsFailedAndIsNotLogged() {
        val connector =
            object : SidecarConnector {
                override suspend fun open(): DuplexStream = throw CancellationException("stray")
            }
        val events =
            runBlocking {
                TunnelingChatCompletionsClient(connector, MacPeer(SSE_MAC), linkEvents = collapser, clock = { now })
                    .stream(listOf(ChatMessage(Role.User, "hello")))
                    .toList()
                    .also { collapser.flush() }
            }
        assertEquals(TunnelingChatCompletionsClient.MAC_UNREACHABLE, (events.single() as StreamEvent.Failed).code)
        assertTrue(log.links.isEmpty())
    }

    @Test
    fun aThrownErrorIsMappedByTypeNotMessage() {
        run(null)
        assertEquals(LinkFailure.DROPPED, log.links.single().failure)
        assertTrue(log.events.none { it.toString().contains("secret") })
    }

    @Test
    fun aServerErrorIsAnHttpStatusFailure() {
        run(SSE_HELLO + "\n" + SSE_TUNNEL_OK + "\n" + head("503 Service Unavailable") + "{}")
        assertEquals(LinkFailure.HTTP_STATUS to 503, log.links.single().let { it.failure to it.httpStatus })
    }

    @Test
    fun aCompletedStreamRecordsOk() {
        val body = head("200 OK") + "data: [DONE]\n\n"
        run(SSE_HELLO + "\n" + SSE_TUNNEL_OK + "\n" + body)
        assertTrue(log.links.single().ok)
    }
}
