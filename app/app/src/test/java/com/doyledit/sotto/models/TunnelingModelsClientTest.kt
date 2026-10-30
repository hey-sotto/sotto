// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.models

import com.doyledit.sotto.transport.DuplexStream
import com.doyledit.sotto.transport.MacPeer
import com.doyledit.sotto.transport.SidecarConnector
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream

private const val MAC = "5660d5c84571639dddf3f692262f183f0842ab0c36f246bf1deaecec7d8bf7de"
private const val HELLO_OK =
    """{"id":"1","ok":true,"result":{"protocol_version":1,"role":"dial",""" +
        """"node_id":"$MAC","sidecar_version":"0.1.0","tcp_port":0}}"""
private const val EVALUATIONS_URL = "https://sotto.doyled-it.com/evaluations.html"
private const val TUNNEL_OK = """{"id":"2","ok":true,"result":{"direct":true,"relay_url":null}}"""
private const val TUNNEL_ERR =
    """{"id":"2","ok":false,"error":{"code":"dial_timeout","message":"dial deadline exceeded"}}"""

/**
 * Drives the real model client against an in-memory [SidecarConnector] that replays exactly
 * what a live sidecar returns (two ok control lines, then an HTTP/1.1 response), so no
 * sidecar, socket, or network is needed. It covers the three model-management operations of
 * docs/specs/api.md section 6.1: `GET /v1/models`, `POST /v1/models/active`, and the
 * newline-delimited `POST /v1/models/pull` progress stream.
 */
class TunnelingModelsClientTest {
    private class FakeConnector(private val serverBytes: ByteArray) : SidecarConnector {
        val sent = ByteArrayOutputStream()

        override suspend fun open() = DuplexStream(ByteArrayInputStream(serverBytes), sent)
    }

    private fun control(): String = HELLO_OK + "\n" + TUNNEL_OK + "\n"

    private fun jsonResponse(body: String): String =
        buildString {
            append("HTTP/1.1 200 OK\r\n")
            append("Content-Type: application/json\r\n")
            append("Content-Length: ${body.toByteArray().size}\r\n")
            append("Connection: close\r\n\r\n")
            append(body)
        }

    /** Wrap one ndjson line in an HTTP/1.1 chunk, as the sidecar's passthrough delivers it. */
    private fun chunk(line: String): String {
        val bytes = line.toByteArray()
        return "${bytes.size.toString(16)}\r\n$line\r\n"
    }

    private fun ndjsonResponse(vararg lines: String): String =
        buildString {
            append("HTTP/1.1 200 OK\r\n")
            append("Content-Type: application/x-ndjson\r\n")
            append("Transfer-Encoding: chunked\r\n\r\n")
            lines.forEach { append(chunk(it)) }
            append("0\r\n\r\n")
        }

    private fun server(http: String): ByteArray = (control() + http).toByteArray()

    private fun client(bytes: ByteArray) = TunnelingModelsClient(FakeConnector(bytes), MacPeer(MAC))

    @Test
    fun catalogParsesInstalledActiveAndLoaded() =
        runBlocking {
            val body =
                """{"models":[{"name":"gemma4:26b","size":42,"modified_at":"2026-01-01T00:00:00Z",""" +
                    """"evaluation":null}],""" +
                    """"active":"gemma4:26b","recommended":"gemma4:26b","evaluations_url":"$EVALUATIONS_URL",""" +
                    """"loaded":[{"name":"gemma4:26b","size_vram":7,"expires_at":"2099-01-01T00:00:00Z"}]}"""

            val catalog = client(server(jsonResponse(body))).catalog()

            assertEquals(listOf(InstalledModel("gemma4:26b", 42, "2026-01-01T00:00:00Z")), catalog.models)
            assertEquals("gemma4:26b", catalog.active)
            assertEquals(listOf(LoadedModel("gemma4:26b", 7, "2099-01-01T00:00:00Z")), catalog.loaded)
        }

    @Test
    fun catalogDecodesRecommendedUrlAndEvaluations() =
        runBlocking {
            val body =
                """{"models":[""" +
                    """{"name":"gemma4:26b-mlx","size":1,"modified_at":null,""" +
                    """"evaluation":{"verdict":"recommended","summary":"Recommended"}},""" +
                    """{"name":"qwen3:8b","size":2,"modified_at":null,""" +
                    """"evaluation":{"verdict":"weaker","summary":"Usable, weaker than the recommended model"}},""" +
                    """{"name":"llama3:8b","size":3,"modified_at":null,"evaluation":null}],""" +
                    """"active":"qwen3:8b","recommended":"gemma4:26b-mlx",""" +
                    """"evaluations_url":"$EVALUATIONS_URL","loaded":[]}"""

            val catalog = client(server(jsonResponse(body))).catalog()

            assertEquals("gemma4:26b-mlx", catalog.recommended)
            assertEquals(EVALUATIONS_URL, catalog.evaluationsUrl)
            assertEquals("qwen3:8b", catalog.active)
            assertEquals(
                listOf(
                    ModelEvaluation("recommended", "Recommended"),
                    ModelEvaluation("weaker", "Usable, weaker than the recommended model"),
                    null,
                ),
                catalog.models.map(InstalledModel::evaluation),
            )
        }

    @Test
    fun catalogSendsHandshakeAndTargetsTheModelsEndpoint() =
        runBlocking {
            val body =
                """{"models":[],"active":"gemma4:26b","recommended":"gemma4:26b",""" +
                    """"evaluations_url":"$EVALUATIONS_URL","loaded":[]}"""
            val connector = FakeConnector(server(jsonResponse(body)))
            TunnelingModelsClient(connector, MacPeer(MAC)).catalog()

            val sent = connector.sent.toByteArray().decodeToString()
            assertTrue("sends hello", sent.contains("\"method\":\"hello\""))
            assertTrue("dials the Mac", sent.contains("\"method\":\"tunnel.open\"") && sent.contains(MAC))
            assertTrue("targets the models endpoint", sent.contains("GET /v1/models"))
        }

    @Test
    fun setActivePinsAModelAndReturnsTheEchoedActive() =
        runBlocking {
            val connector = FakeConnector(server(jsonResponse("""{"active":"gemma4:31b"}""")))
            val active = TunnelingModelsClient(connector, MacPeer(MAC)).setActive("gemma4:31b")

            assertEquals("gemma4:31b", active)
            val sent = connector.sent.toByteArray().decodeToString()
            assertTrue("posts to the active endpoint", sent.contains("POST /v1/models/active"))
            assertTrue("carries the requested tag", sent.contains("\"model\":\"gemma4:31b\""))
        }

    @Test
    fun setActiveThrowsWhenTheMacRejectsTheTag() {
        // A blank or missing tag is a 422 on the Mac; the client surfaces it as a failure
        // rather than reporting a model that was never put in use.
        val http = "HTTP/1.1 422 Unprocessable Entity\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
        assertThrows(IllegalStateException::class.java) {
            runBlocking { client(server(http)).setActive("gemma4:31b") }
        }
    }

    @Test
    fun pullStreamsEachProgressLine() =
        runBlocking {
            val http =
                ndjsonResponse(
                    """{"status":"pulling manifest"}""",
                    """{"status":"downloading","total":100,"completed":40}""",
                    """{"status":"success"}""",
                )

            val progress = client(server(http)).pull("gemma4:26b").toList()

            assertEquals(
                listOf(
                    PullProgress("pulling manifest"),
                    PullProgress("downloading", total = 100, completed = 40),
                    PullProgress("success"),
                ),
                progress,
            )
        }

    @Test
    fun catalogThrowsOnAnHttpError() {
        val http = "HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
        assertThrows(IllegalStateException::class.java) {
            runBlocking { client(server(http)).catalog() }
        }
    }

    @Test
    fun pullThrowsWhenTheTunnelCannotOpen() {
        val bytes = (HELLO_OK + "\n" + TUNNEL_ERR + "\n").toByteArray()
        assertThrows(IllegalStateException::class.java) {
            runBlocking { TunnelingModelsClient(FakeConnector(bytes), MacPeer(MAC)).pull("x").toList() }
        }
    }
}
