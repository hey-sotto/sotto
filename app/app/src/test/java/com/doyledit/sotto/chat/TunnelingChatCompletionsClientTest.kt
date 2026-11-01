// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import com.doyledit.sotto.transport.DuplexStream
import com.doyledit.sotto.transport.MacPeer
import com.doyledit.sotto.transport.SidecarConnector
import kotlinx.coroutines.flow.toList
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
private const val TUNNEL_ERR =
    """{"id":"2","ok":false,"error":{"code":"dial_timeout","message":"dial deadline exceeded"}}"""

/**
 * The real chat client speaks the production transport the laptop probe validated:
 * over one duplex connection to the local sidecar it sends the `hello` and
 * `tunnel.open` control frames (NDJSON), then an HTTP POST to /v1/chat/completions
 * whose SSE response streams back through the same passthrough connection.
 *
 * These drive it against an in-memory [SidecarConnector] that replays exactly what a
 * real sidecar returns (two ok control lines, then a chunked HTTP/1.1 SSE body), so
 * no sidecar, no socket, and no network are needed.
 */
class TunnelingChatCompletionsClientTest {
    private class FakeConnector(private val serverBytes: ByteArray) : SidecarConnector {
        val sent = ByteArrayOutputStream()

        override suspend fun open() = DuplexStream(ByteArrayInputStream(serverBytes), sent)
    }

    /** Wrap an SSE payload in one HTTP/1.1 chunk, as the sidecar's passthrough delivers it. */
    private fun chunk(sse: String): String {
        val bytes = sse.toByteArray()
        return "${bytes.size.toString(16)}\r\n$sse\r\n"
    }

    private fun httpResponse(
        status: String,
        vararg sseChunks: String,
    ): String =
        buildString {
            append("HTTP/1.1 $status\r\n")
            append("Content-Type: text/event-stream\r\n")
            append("Transfer-Encoding: chunked\r\n\r\n")
            sseChunks.forEach { append(chunk(it)) }
            append("0\r\n\r\n")
        }

    private fun server(
        control: String,
        http: String,
    ): ByteArray = (control + http).toByteArray()

    @Test
    fun streamsRoleDeltasCompletionAndDoneThroughTheTunnel() =
        runBlocking {
            val http =
                httpResponse(
                    "200 OK",
                    """data: {"choices":[{"delta":{"role":"assistant"}}]}""" + "\n\n",
                    """data: {"choices":[{"delta":{"content":"Hi"}}]}""" + "\n\n",
                    """data: {"choices":[{"delta":{},"finish_reason":"stop"}]}""" + "\n\n",
                    "data: [DONE]\n\n",
                )
            val connector = FakeConnector(server(HELLO_OK + "\n" + TUNNEL_OK + "\n", http))
            val client = TunnelingChatCompletionsClient(connector, MacPeer(MAC))

            val events = client.stream(listOf(ChatMessage(Role.User, "hi"))).toList()

            assertEquals(
                listOf(
                    StreamEvent.RoleStarted,
                    StreamEvent.Delta("Hi"),
                    StreamEvent.Completed("stop"),
                    StreamEvent.Done,
                ),
                events,
            )
        }

    @Test
    fun aTurnEmitsServedByOnceBeforeTheRoleChunk() =
        runBlocking {
            val http =
                httpResponse(
                    "200 OK",
                    """data: {"model":"gemma4:26b-mlx","choices":[{"delta":{"role":"assistant"}}]}""" + "\n\n",
                    """data: {"model":"gemma4:26b-mlx","choices":[{"delta":{"content":"hi"}}]}""" + "\n\n",
                    """data: {"model":"gemma4:26b-mlx","choices":[{"delta":{},"finish_reason":"stop"}]}""" +
                        "\n\n",
                    "data: [DONE]\n\n",
                )
            val connector = FakeConnector(server(HELLO_OK + "\n" + TUNNEL_OK + "\n", http))
            val client = TunnelingChatCompletionsClient(connector, MacPeer(MAC))

            val events = client.stream(listOf(ChatMessage(Role.User, "hi"))).toList()

            assertEquals(
                listOf(
                    StreamEvent.ServedBy("gemma4:26b-mlx"),
                    StreamEvent.RoleStarted,
                    StreamEvent.Delta("hi"),
                    StreamEvent.Completed("stop"),
                    StreamEvent.Done,
                ),
                events,
            )
        }

    @Test
    fun theRequestSendsModelSotto() =
        runBlocking {
            val connector =
                FakeConnector(
                    server(HELLO_OK + "\n" + TUNNEL_OK + "\n", httpResponse("200 OK", "data: [DONE]\n\n")),
                )
            TunnelingChatCompletionsClient(connector, MacPeer(MAC))
                .stream(listOf(ChatMessage(Role.User, "ping"))).toList()

            val requestBody = connector.sent.toByteArray().decodeToString()
            assertTrue(requestBody.contains("\"model\":\"sotto\""))
        }

    @Test
    fun sendsHelloTunnelOpenAndAStreamingChatRequest() =
        runBlocking {
            val connector =
                FakeConnector(
                    server(HELLO_OK + "\n" + TUNNEL_OK + "\n", httpResponse("200 OK", "data: [DONE]\n\n")),
                )
            TunnelingChatCompletionsClient(connector, MacPeer(MAC))
                .stream(listOf(ChatMessage(Role.User, "ping"))).toList()

            val sent = connector.sent.toByteArray().decodeToString()
            assertTrue("sends hello", sent.contains("\"method\":\"hello\""))
            assertTrue("dials the Mac node", sent.contains("\"method\":\"tunnel.open\"") && sent.contains(MAC))
            assertTrue("requests a streaming completion", sent.contains("\"stream\":true"))
            assertTrue("carries the user message", sent.contains("\"content\":\"ping\""))
            assertTrue("targets the chat endpoint", sent.contains("POST /v1/chat/completions"))
        }

    @Test
    fun dialsWithTheMacNodeAddressFromPairing() =
        runBlocking {
            val connector =
                FakeConnector(
                    server(HELLO_OK + "\n" + TUNNEL_OK + "\n", httpResponse("200 OK", "data: [DONE]\n\n")),
                )
            TunnelingChatCompletionsClient(
                connector,
                MacPeer(
                    MAC,
                    relayUrl = "https://relay.example/",
                    directAddresses = listOf("127.0.0.1:60900"),
                ),
            ).stream(listOf(ChatMessage(Role.User, "hi"))).toList()

            val sent = connector.sent.toByteArray().decodeToString()
            assertTrue("includes node_addr", sent.contains("\"node_addr\""))
            assertTrue("includes the direct address", sent.contains("127.0.0.1:60900"))
            assertTrue("includes the relay", sent.contains("\"relay_url\":\"https://relay.example/\""))
        }

    @Test
    fun failsWhenTheTunnelCannotOpen() =
        runBlocking {
            val connector = FakeConnector(server(HELLO_OK + "\n" + TUNNEL_ERR + "\n", ""))
            val events =
                TunnelingChatCompletionsClient(connector, MacPeer(MAC))
                    .stream(listOf(ChatMessage(Role.User, "hi"))).toList()

            assertTrue(events.single() is StreamEvent.Failed)
        }

    @Test
    fun failsOnAnHttpError() =
        runBlocking {
            val connector =
                FakeConnector(
                    server(HELLO_OK + "\n" + TUNNEL_OK + "\n", httpResponse("502 Bad Gateway")),
                )
            val events =
                TunnelingChatCompletionsClient(connector, MacPeer(MAC))
                    .stream(listOf(ChatMessage(Role.User, "hi"))).toList()

            val failed = events.last() as StreamEvent.Failed
            assertEquals(
                "a Mac that answered with a status is not unreachable",
                TunnelingChatCompletionsClient.MAC_HTTP_ERROR,
                failed.code,
            )
        }

    @Test
    fun tagsALockedMacWithItsOwnCode() =
        runBlocking {
            // A 503 whose body carries orchestrator_locked must be surfaced as its own code so
            // the unlocking decorator retries only a genuinely locked turn (issue #363).
            val body = """{"error":{"type":"service_unavailable","code":"orchestrator_locked"}}"""
            val connector =
                FakeConnector(
                    server(HELLO_OK + "\n" + TUNNEL_OK + "\n", httpResponse("503 Service Unavailable", body)),
                )
            val events =
                TunnelingChatCompletionsClient(connector, MacPeer(MAC))
                    .stream(listOf(ChatMessage(Role.User, "hi"))).toList()

            val failed = events.last() as StreamEvent.Failed
            assertEquals(TunnelingChatCompletionsClient.ORCHESTRATOR_LOCKED, failed.code)
        }

    @Test
    fun aNonLockedServiceUnavailableStaysAPlainHttpError() =
        runBlocking {
            // 503 alone is not a lock: only the orchestrator_locked body earns the lock code.
            val body = """{"error":{"code":"model_backend_unavailable"}}"""
            val connector =
                FakeConnector(
                    server(HELLO_OK + "\n" + TUNNEL_OK + "\n", httpResponse("503 Service Unavailable", body)),
                )
            val events =
                TunnelingChatCompletionsClient(connector, MacPeer(MAC))
                    .stream(listOf(ChatMessage(Role.User, "hi"))).toList()

            val failed = events.last() as StreamEvent.Failed
            assertEquals(TunnelingChatCompletionsClient.MAC_HTTP_ERROR, failed.code)
        }

    @Test
    fun reportsAMissingResponseAsAnUnreachableMac() =
        runBlocking {
            // The tunnel opened but nothing answered on the far side: the orchestrator is
            // stopped. That is the case the on-device fallback exists for.
            val connector = FakeConnector(server(HELLO_OK + "\n" + TUNNEL_OK + "\n", ""))
            val events =
                TunnelingChatCompletionsClient(connector, MacPeer(MAC))
                    .stream(listOf(ChatMessage(Role.User, "hi"))).toList()

            val failed = events.last() as StreamEvent.Failed
            assertEquals(TunnelingChatCompletionsClient.MAC_UNREACHABLE, failed.code)
        }

    @Test
    fun failsWhenTheStreamEndsWithoutDone() =
        runBlocking {
            val http = httpResponse("200 OK", """data: {"choices":[{"delta":{"content":"hi"}}]}""" + "\n\n")
            val connector = FakeConnector(server(HELLO_OK + "\n" + TUNNEL_OK + "\n", http))
            val events =
                TunnelingChatCompletionsClient(connector, MacPeer(MAC))
                    .stream(listOf(ChatMessage(Role.User, "hi"))).toList()

            assertTrue(events.last() is StreamEvent.Failed)
        }

    @Test
    fun aVoiceTurnCarriesItsTurnIdHeaderAndATypedTurnDoesNot() =
        runBlocking {
            val turnId = "0b7c6d2e-1f3a-4c5b-9d8e-7f6a5b4c3d2e"
            val voiced =
                FakeConnector(server(HELLO_OK + "\n" + TUNNEL_OK + "\n", httpResponse("200 OK", "data: [DONE]\n\n")))
            TunnelingChatCompletionsClient(voiced, MacPeer(MAC))
                .stream(listOf(ChatMessage(Role.User, "ping")), voice = true, turnId = turnId).toList()
            val typed =
                FakeConnector(server(HELLO_OK + "\n" + TUNNEL_OK + "\n", httpResponse("200 OK", "data: [DONE]\n\n")))
            TunnelingChatCompletionsClient(typed, MacPeer(MAC))
                .stream(listOf(ChatMessage(Role.User, "ping"))).toList()

            assertTrue(voiced.sent.toByteArray().decodeToString().contains("X-Sotto-Turn-Id: $turnId\r\n"))
            assertFalse(typed.sent.toByteArray().decodeToString().contains("X-Sotto-Turn-Id"))
        }

    @Test
    fun aTurnIdOutsideTheContractFormatIsNotSent() =
        runBlocking {
            // The Mac answers a malformed id with a 400; the phone never mints one, but a bad
            // value must not cost the turn either.
            val connector =
                FakeConnector(server(HELLO_OK + "\n" + TUNNEL_OK + "\n", httpResponse("200 OK", "data: [DONE]\n\n")))
            TunnelingChatCompletionsClient(connector, MacPeer(MAC))
                .stream(listOf(ChatMessage(Role.User, "ping")), voice = true, turnId = "bad id\r\nX-Evil: 1").toList()

            assertFalse(connector.sent.toByteArray().decodeToString().contains("X-Sotto-Turn-Id"))
        }
}
