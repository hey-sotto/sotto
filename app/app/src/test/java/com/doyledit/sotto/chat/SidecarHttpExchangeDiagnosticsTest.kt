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
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
import java.io.IOException

private const val DX_MAC = "5660d5c84571639dddf3f692262f183f0842ab0c36f246bf1deaecec7d8bf7de"
private const val DX_HELLO =
    """{"id":"1","ok":true,"result":{"protocol_version":1,"role":"dial","node_id":"$DX_MAC"}}"""
private const val DX_TUNNEL = """{"id":"2","ok":true,"result":{"direct":true,"relay_url":null}}"""

/** The data plane records one failure per failed request and at most one ok a minute (issue #464). */
class SidecarHttpExchangeDiagnosticsTest {
    private var now = 0L
    private val log = RecordingDiagnosticsLog()

    private class Connector(private val reply: String?) : SidecarConnector {
        override suspend fun open(): DuplexStream {
            val text = reply ?: throw IOException("secret socket detail")
            val server = (DX_HELLO + "\n" + DX_TUNNEL + "\n" + text).toByteArray()
            return DuplexStream(ByteArrayInputStream(server), ByteArrayOutputStream())
        }
    }

    // One collapser for the test, as production shares one across the per-call clients.
    private val collapser =
        LinkEventCollapser(
            log,
            LinkPlane.DATA,
            FakeDeviceContext,
            clock = { now },
            okMinIntervalMillis = LinkEventCollapser.DATA_OK_MIN_INTERVAL_MILLIS,
        )

    private fun exchange(reply: String?) =
        SidecarHttpExchange(
            Connector(reply),
            MacPeer(DX_MAC),
            Dispatchers.Unconfined,
            kotlinx.serialization.json.Json,
            collapser,
        )

    private fun http(status: String) = "HTTP/1.1 $status\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}"

    @Test
    fun aFailedRequestRecordsADataFailureWithoutTheMessage() =
        runBlocking {
            val e = exchange(null)
            runCatching { e.send("GET", "/v1/chats", null) }
            now += 1
            runCatching { e.send("GET", "/v1/chats", null) }

            // Same failure twice folds into one event once something ends the streak.
            val ok = exchange(http("200 OK"))
            ok.send("GET", "/health", null)

            val failures = log.links.filter { !it.ok }
            assertEquals(1, failures.size)
            assertEquals(2, failures.single().repeats)
            assertEquals(LinkFailure.DROPPED, failures.single().failure)
            assertTrue(log.events.none { it.toString().contains("secret") })
        }

    @Test
    fun anOkIsRecordedAtMostOncePerMinute() =
        runBlocking {
            val e = exchange(http("200 OK"))
            e.send("GET", "/health", null)
            now += 5_000
            e.send("GET", "/health", null)
            now += 60_000
            e.send("GET", "/health", null)
            assertEquals(2, log.links.count { it.ok })
        }

    @Test
    fun aServerErrorIsAnHttpStatusFailureAndAnApplicationAnswerIsOk() =
        runBlocking {
            exchange(http("503 Service Unavailable")).send("GET", "/v1/chats", null)
            exchange(http("404 Not Found")).send("GET", "/v1/chats/x", null)
            collapser.flush()

            assertEquals(LinkFailure.HTTP_STATUS to 503, log.links[0].let { it.failure to it.httpStatus })
            assertTrue(log.links[1].ok)
        }
}
