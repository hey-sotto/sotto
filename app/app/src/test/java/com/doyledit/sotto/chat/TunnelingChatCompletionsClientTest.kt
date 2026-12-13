// SPDX-License-Identifier: AGPL-3.0-only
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

    /** What a turn sends with the think flag set as [think] (the voice flag as [voice]). */
    private fun sentWithThink(
        think: Boolean,
        voice: Boolean,
    ): String {
        val connector =
            FakeConnector(server(HELLO_OK + "\n" + TUNNEL_OK + "\n", httpResponse("200 OK", "data: [DONE]\n\n")))
        runBlocking {
            TunnelingChatCompletionsClient(connector, MacPeer(MAC))
                .stream(
                    listOf(ChatMessage(Role.User, "why is the sky blue")),
                    voice = voice,
                    turnId = null,
                    binding = null,
                    think = think,
                ).toList()
        }
        return connector.sent.toByteArray().decodeToString()
    }

    @Test
    fun completionRequestSendsXSottoThinkWhenThinking() {
        assertTrue(sentWithThink(think = true, voice = false).contains("X-Sotto-Think: 1\r\n"))
    }

    @Test
    fun completionRequestOmitsTheThinkHeaderByDefault() {
        assertFalse(sentWithThink(think = false, voice = false).contains("X-Sotto-Think"))
    }

    @Test
    fun completionRequestNeverSendsThinkOnAVoiceTurn() {
        assertFalse(sentWithThink(think = true, voice = true).contains("X-Sotto-Think"))
    }

    /** A 200 SSE response whose head carries the routing ids the Mac echoes (api.md 7.4). */
    private fun routedResponse(
        headers: String,
        vararg sseChunks: String,
    ): String =
        buildString {
            append("HTTP/1.1 200 OK\r\n")
            append("Content-Type: text/event-stream\r\n")
            append(headers)
            append("Transfer-Encoding: chunked\r\n\r\n")
            sseChunks.forEach { append(chunk(it)) }
            append("0\r\n\r\n")
        }

    private fun sentBy(binding: ChatBinding?): String {
        val connector =
            FakeConnector(server(HELLO_OK + "\n" + TUNNEL_OK + "\n", httpResponse("200 OK", "data: [DONE]\n\n")))
        runBlocking {
            TunnelingChatCompletionsClient(connector, MacPeer(MAC))
                .stream(
                    listOf(ChatMessage(Role.User, "ping")),
                    voice = false,
                    turnId = null,
                    binding = binding,
                    think = false,
                )
                .toList()
        }
        return connector.sent.toByteArray().decodeToString()
    }

    @Test
    fun aBoundTurnSendsBothRoutingHeaders() {
        val sent = sentBy(ChatBinding(chatId = "4f1c2b9e-7d3a-4e8b-9c1d-2a3b4c5d6e7f", projectId = "proj_123"))

        assertTrue(sent.contains("X-Sotto-Project-Id: proj_123\r\n"))
        assertTrue(sent.contains("X-Sotto-Chat-Id: 4f1c2b9e-7d3a-4e8b-9c1d-2a3b4c5d6e7f\r\n"))
        // Headers only: a body field that disagreed with a header would be a 400 id_conflict.
        assertFalse(sent.contains("\"chat_id\""))
        assertFalse(sent.contains("\"project_id\""))
    }

    @Test
    fun anUnboundTurnSendsNoRoutingHeaders() {
        val sent = sentBy(null)

        assertFalse(sent.contains("X-Sotto-Project-Id"))
        assertFalse(sent.contains("X-Sotto-Chat-Id"))
    }

    @Test
    fun aNewChatInAProjectSendsOnlyTheProjectHeader() {
        val sent = sentBy(ChatBinding(chatId = null, projectId = "p-trips"))

        assertTrue(sent.contains("X-Sotto-Project-Id: p-trips\r\n"))
        assertFalse(sent.contains("X-Sotto-Chat-Id"))
    }

    /** What a turn sends from a client built for [origin] (the default client when null). */
    private fun sentFrom(
        origin: ChatOrigin?,
        voice: Boolean,
    ): String {
        val connector =
            FakeConnector(server(HELLO_OK + "\n" + TUNNEL_OK + "\n", httpResponse("200 OK", "data: [DONE]\n\n")))
        val client =
            if (origin == null) {
                TunnelingChatCompletionsClient(connector, MacPeer(MAC))
            } else {
                TunnelingChatCompletionsClient(connector, MacPeer(MAC), origin = origin)
            }
        runBlocking {
            client
                .stream(
                    listOf(ChatMessage(Role.User, "set a timer")),
                    voice = voice,
                    turnId = null,
                    binding = null,
                    think = false,
                )
                .toList()
        }
        return connector.sent.toByteArray().decodeToString()
    }

    @Test
    fun wakeOriginHeaderOnlyFromOverlay() {
        // The overlay's client says the turn came from the wake word; a typed turn says nothing.
        assertTrue(sentFrom(ChatOrigin.WAKE, voice = true).contains("X-Sotto-Origin: wake\r\n"))
        assertFalse(sentFrom(ChatOrigin.APP, voice = false).contains("X-Sotto-Origin"))
        assertFalse(sentFrom(null, voice = false).contains("X-Sotto-Origin"))
        // The origin is a constructor value threaded from the factory: the pairing-aware client
        // the overlay builds hands it to the tunneling client, and the default is the app's.
        val overlay =
            PairingAwareChatCompletionsClient("/tmp/sidecar.sock", null, origin = ChatOrigin.WAKE) { MacPeer(MAC) }
        val inApp = PairingAwareChatCompletionsClient("/tmp/sidecar.sock", null) { MacPeer(MAC) }
        assertEquals(ChatOrigin.WAKE, (overlay.delegate() as TunnelingChatCompletionsClient).origin)
        assertEquals(ChatOrigin.APP, (inApp.delegate() as TunnelingChatCompletionsClient).origin)
    }

    @Test
    fun inAppVoiceSendsNoOrigin() {
        val sent = sentFrom(ChatOrigin.APP, voice = true)

        assertTrue(sent.contains("X-Sotto-Voice: true\r\n"))
        assertFalse(sent.contains("X-Sotto-Origin"))
    }

    @Test
    fun aBoundChatWithNoProjectSendsOnlyTheChatHeader() {
        val sent = sentBy(ChatBinding(chatId = "c-1", projectId = null))

        assertTrue(sent.contains("X-Sotto-Chat-Id: c-1\r\n"))
        assertFalse(sent.contains("X-Sotto-Project-Id"))
    }

    @Test
    fun aRoutingIdThatCouldBreakTheHeaderBlockIsNotSent() {
        val sent = sentBy(ChatBinding(chatId = "c-1\r\nX-Evil: 1", projectId = "p 1"))

        assertFalse(sent.contains("X-Sotto-Chat-Id"))
        assertFalse(sent.contains("X-Sotto-Project-Id"))
        assertFalse(sent.contains("X-Evil"))
    }

    @Test
    fun theEchoedRoutingIdsArriveAsTheFirstEvent() =
        runBlocking {
            val http =
                routedResponse(
                    "x-sotto-project-id: p-default\r\nX-Sotto-Chat-Id: c-1\r\n",
                    """data: {"model":"gemma4:31b-mlx","choices":[{"delta":{"role":"assistant"}}]}""" + "\n\n",
                    """data: {"model":"gemma4:31b-mlx","choices":[{"delta":{},"finish_reason":"stop"}]}""" +
                        "\n\n",
                    "data: [DONE]\n\n",
                )
            val connector = FakeConnector(server(HELLO_OK + "\n" + TUNNEL_OK + "\n", http))

            val client = TunnelingChatCompletionsClient(connector, MacPeer(MAC))

            val events = client.stream(listOf(ChatMessage(Role.User, "hi"))).toList()

            assertEquals(StreamEvent.Routed(projectId = "p-default", chatId = "c-1"), events.first())
            assertEquals(StreamEvent.ServedBy("gemma4:31b-mlx"), events[1])
            assertEquals(StreamEvent.Done, events.last())
        }

    @Test
    fun aResponseWithNoRoutingHeadersEmitsNoRoutingEvent() =
        runBlocking {
            val connector =
                FakeConnector(server(HELLO_OK + "\n" + TUNNEL_OK + "\n", httpResponse("200 OK", "data: [DONE]\n\n")))

            val client = TunnelingChatCompletionsClient(connector, MacPeer(MAC))

            val events = client.stream(listOf(ChatMessage(Role.User, "hi"))).toList()

            assertEquals(listOf<StreamEvent>(StreamEvent.Done), events)
        }

    private fun failureFor404(code: String): StreamEvent.Failed {
        val envelope =
            """{"error":{"message":"gone","type":"not_found","param":"chat_id","code":"$code"}}"""
        val http =
            "HTTP/1.1 404 Not Found\r\nContent-Type: application/json\r\n" +
                "Content-Length: ${envelope.length}\r\nConnection: close\r\n\r\n$envelope"
        val connector = FakeConnector(server(HELLO_OK + "\n" + TUNNEL_OK + "\n", http))
        val binding = ChatBinding(chatId = "c-1", projectId = "p-default")
        return runBlocking {
            TunnelingChatCompletionsClient(connector, MacPeer(MAC))
                .stream(
                    listOf(ChatMessage(Role.User, "hi")),
                    voice = false,
                    turnId = null,
                    binding = binding,
                    think = false,
                )
                .toList()
                .single() as StreamEvent.Failed
        }
    }

    @Test
    fun aChatTheMacNoLongerHasIsReportedAsGone() {
        val failed = failureFor404("chat_not_found")

        assertEquals(TunnelingChatCompletionsClient.CHAT_GONE, failed.code)
        assertEquals(CHAT_GONE_NOTICE, failed.message)
    }

    @Test
    fun aProjectTheMacNoLongerHasIsReportedAsGone() {
        assertEquals(TunnelingChatCompletionsClient.CHAT_GONE, failureFor404("project_not_found").code)
    }

    @Test
    fun anyOtherNotFoundStaysAPlainHttpError() {
        assertEquals(TunnelingChatCompletionsClient.MAC_HTTP_ERROR, failureFor404("model_not_found").code)
    }

    @Test
    fun aTurnDuringAKeyRotationSaysSoInsteadOfAnOpaqueHttp503() {
        val envelope =
            """{"error":{"message":"rotating","type":"service_unavailable","param":null,""" +
                """"code":"rotation_in_progress"}}"""
        val http =
            "HTTP/1.1 503 Service Unavailable\r\nRetry-After: 2\r\nContent-Type: application/json\r\n" +
                "Content-Length: ${envelope.length}\r\nConnection: close\r\n\r\n$envelope"
        val connector = FakeConnector(server(HELLO_OK + "\n" + TUNNEL_OK + "\n", http))

        val failed =
            runBlocking {
                TunnelingChatCompletionsClient(connector, MacPeer(MAC))
                    .stream(listOf(ChatMessage(Role.User, "hi")))
                    .toList()
                    .single() as StreamEvent.Failed
            }

        assertEquals("The Mac is rotating its key, try again in a moment.", failed.message)
        assertEquals(TunnelingChatCompletionsClient.ROTATION_IN_PROGRESS, failed.code)
    }
}
