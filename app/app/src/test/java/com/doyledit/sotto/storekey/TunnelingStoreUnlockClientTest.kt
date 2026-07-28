// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.storekey

import com.doyledit.sotto.transport.DuplexStream
import com.doyledit.sotto.transport.MacPeer
import com.doyledit.sotto.transport.SidecarConnector
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream

private const val MAC = "5660d5c84571639dddf3f692262f183f0842ab0c36f246bf1deaecec7d8bf7de"
private const val HELLO_OK =
    """{"id":"1","ok":true,"result":{"protocol_version":1,"role":"dial",""" +
        """"node_id":"$MAC","sidecar_version":"0.1.0","tcp_port":0}}"""
private const val TUNNEL_OK = """{"id":"2","ok":true,"result":{"direct":true,"relay_url":null}}"""

class TunnelingStoreUnlockClientTest {
    private class FakeConnector(private val serverBytes: ByteArray) : SidecarConnector {
        val sent = ByteArrayOutputStream()

        override suspend fun open() = DuplexStream(ByteArrayInputStream(serverBytes), sent)
    }

    private fun control() = HELLO_OK + "\n" + TUNNEL_OK + "\n"

    private fun http(
        status: String,
        body: String,
    ) = buildString {
        append("HTTP/1.1 $status\r\n")
        append("Content-Type: application/json\r\n")
        append("Content-Length: ${body.toByteArray().size}\r\n")
        append("Connection: close\r\n\r\n")
        append(body)
    }

    private fun server(httpResponse: String) = (control() + httpResponse).toByteArray()

    private fun client(bytes: ByteArray): Pair<TunnelingStoreUnlockClient, FakeConnector> {
        val connector = FakeConnector(bytes)
        return TunnelingStoreUnlockClient(connector) { MacPeer(MAC) } to connector
    }

    private class FailingConnector : SidecarConnector {
        override suspend fun open(): DuplexStream = throw java.io.IOException("sidecar socket not up")
    }

    @Test
    fun readinessReportsReadyOn200() =
        runBlocking {
            val (c, _) = client(server(http("200 OK", """{"status":"ready"}""")))
            assertEquals(Readiness.Ready, c.readiness())
        }

    @Test
    fun readinessReportsLockedOn503OrchestratorLocked() =
        runBlocking {
            val body = """{"error":{"message":"locked","type":"service_unavailable","code":"orchestrator_locked"}}"""
            val (c, _) = client(server(http("503 Service Unavailable", body)))
            assertEquals(Readiness.Locked, c.readiness())
        }

    @Test
    fun readinessReportsUnavailableOnAnotherError() =
        runBlocking {
            val body = """{"error":{"code":"model_backend_unavailable"}}"""
            val (c, _) = client(server(http("503 Service Unavailable", body)))
            assertEquals(Readiness.Unavailable, c.readiness())
        }

    @Test
    fun readinessReportsUnavailableWhenUnpaired() =
        runBlocking {
            val c = TunnelingStoreUnlockClient(FakeConnector(ByteArray(0))) { null }
            assertEquals(Readiness.Unavailable, c.readiness())
        }

    @Test
    fun readinessTargetsHealthReady() =
        runBlocking {
            val (c, connector) = client(server(http("200 OK", """{"status":"ready"}""")))
            c.readiness()
            val sent = connector.sent.toByteArray().decodeToString()
            assertTrue("dials the Mac", sent.contains("\"method\":\"tunnel.open\"") && sent.contains(MAC))
            assertTrue("targets readiness", sent.contains("GET /health/ready"))
        }

    @Test
    fun unlockPostsTheKeyAndReturnsTrueOn200() =
        runBlocking {
            val (c, connector) = client(server(http("200 OK", """{"status":"unlocked"}""")))
            val ok = c.unlock("QUJD")
            assertTrue(ok)
            val sent = connector.sent.toByteArray().decodeToString()
            assertTrue("posts to unlock", sent.contains("POST /v1/unlock"))
            assertTrue("carries the base64 key", sent.contains("\"key\":\"QUJD\""))
        }

    @Test
    fun unlockReturnsFalseOnError() =
        runBlocking {
            val body = """{"error":{"code":"invalid_key"}}"""
            val (c, _) = client(server(http("400 Bad Request", body)))
            assertFalse(c.unlock("bad"))
        }

    @Test
    fun readinessReportsUnavailableWhenTheSidecarCannotBeOpened() =
        runBlocking {
            val c = TunnelingStoreUnlockClient(FailingConnector()) { MacPeer(MAC) }
            assertEquals(Readiness.Unavailable, c.readiness())
        }

    @Test
    fun unlockReturnsFalseWhenUnpaired() =
        runBlocking {
            val c = TunnelingStoreUnlockClient(FakeConnector(ByteArray(0))) { null }
            assertFalse(c.unlock("QUJD"))
        }
}
