// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.chat

import com.doyledit.sotto.transport.DuplexStream
import com.doyledit.sotto.transport.MacPeer
import com.doyledit.sotto.transport.SidecarConnector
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
private const val TUNNEL_OK = """{"id":"2","ok":true,"result":{"direct":true,"relay_url":null}}"""

/**
 * The transport-backed chat client speaks the same tunnel the completions client does:
 * over one duplex connection per call it sends `hello` and `tunnel.open`, then a plain
 * HTTP request to the `/v1/chats` surface. These drive it against an in-memory
 * [SidecarConnector] that replays exactly what a real sidecar returns, so no sidecar,
 * socket, or network is used.
 */
class TunnelingChatsClientTest {
    /** Replays one queued server script per [open]; records each request stream. */
    private class FakeConnector(private vararg val servers: ByteArray) : SidecarConnector {
        val requests = mutableListOf<ByteArrayOutputStream>()
        private var index = 0

        override suspend fun open(): DuplexStream {
            val sent = ByteArrayOutputStream()
            requests += sent
            return DuplexStream(ByteArrayInputStream(servers[index++]), sent)
        }

        fun lastRequest(): String = requests.last().toByteArray().decodeToString()
    }

    private fun response(
        status: String,
        body: String,
    ): String =
        buildString {
            append("HTTP/1.1 $status\r\n")
            append("Content-Type: application/json\r\n")
            append("Content-Length: ${body.toByteArray().size}\r\n")
            append("Connection: close\r\n\r\n")
            append(body)
        }

    private fun noContent(status: String): String =
        buildString {
            append("HTTP/1.1 $status\r\n")
            append("Connection: close\r\n\r\n")
        }

    private fun server(http: String): ByteArray = (HELLO_OK + "\n" + TUNNEL_OK + "\n" + http).toByteArray()

    private fun client(vararg servers: ByteArray): Pair<TunnelingChatsClient, FakeConnector> {
        val connector = FakeConnector(*servers)
        return TunnelingChatsClient(connector, MacPeer(MAC)) to connector
    }

    @Test
    fun listReturnsChatsFromThePage() =
        runBlocking {
            val page =
                """{"items":[""" +
                    """{"id":"c1","project_id":"p-default","title":"Groceries","created_at":2.0},""" +
                    """{"id":"c2","project_id":null,"title":null,"created_at":1.0}""" +
                    """],"next_cursor":null}"""
            val (chats, connector) = client(server(response("200 OK", page)))

            val result = chats.list()

            // The project rides along so opening a chat can address it under its project (#444).
            assertEquals(listOf(Chat("c1", "Groceries", 2.0, "p-default"), Chat("c2", null, 1.0)), result)
            assertTrue(connector.lastRequest(), connector.lastRequest().contains("GET /v1/chats?limit=200 HTTP/1.1"))
        }

    @Test
    fun renameSendsAPatchWithTheNewTitle() =
        runBlocking {
            val renamed = """{"id":"c1","project_id":null,"title":"Renamed","created_at":2.0}"""
            val (chats, connector) = client(server(response("200 OK", renamed)))

            val result = chats.rename("c1", "Renamed")

            assertEquals("Renamed", result.title)
            val request = connector.lastRequest()
            assertTrue(request, request.contains("PATCH /v1/chats/c1 HTTP/1.1"))
            assertTrue(request, request.contains("\"title\":\"Renamed\""))
        }

    @Test
    fun deleteSendsADeleteAndSucceedsOn204() =
        runBlocking {
            val (chats, connector) = client(server(noContent("204 No Content")))

            chats.delete("c1")

            assertTrue(connector.lastRequest(), connector.lastRequest().contains("DELETE /v1/chats/c1 HTTP/1.1"))
        }

    @Test
    fun deleteThrowsWhenTheChatIsUnknown() {
        val (chats, _) = client(server(response("404 Not Found", """{"error":{"type":"not_found"}}""")))

        assertThrows(IllegalStateException::class.java) {
            runBlocking { chats.delete("missing") }
        }
    }

    @Test
    fun messagesMapVisibleRolesAndDropTheRest() =
        runBlocking {
            val page =
                """{"items":[""" +
                    """{"id":"m1","chat_id":"c1","role":"user","content":"hi","created_at":1.0},""" +
                    """{"id":"m2","chat_id":"c1","role":"assistant","content":"hello","created_at":2.0},""" +
                    """{"id":"m3","chat_id":"c1","role":"tool","content":"{}","created_at":3.0}""" +
                    """],"next_cursor":null}"""
            val (chats, connector) = client(server(response("200 OK", page)))

            val result = chats.messages("c1")

            assertEquals(listOf(ChatMessage(Role.User, "hi"), ChatMessage(Role.Assistant, "hello")), result)
            assertTrue(
                connector.lastRequest(),
                connector.lastRequest().contains("GET /v1/chats/c1/messages?limit=200 HTTP/1.1"),
            )
        }

    @Test
    fun messagesFollowTheCursorToTheNewestMessages() =
        runBlocking {
            // A long chat spans several oldest-first pages; reopening it must reach the latest
            // exchange, which is the context the next turn needs (#444).
            val first =
                """{"items":[{"id":"m1","chat_id":"c1","role":"user","content":"oldest","created_at":1.0}],""" +
                    """"next_cursor":"eyJ0IjoxLjB9+/="}"""
            val last =
                """{"items":[{"id":"m2","chat_id":"c1","role":"assistant","content":"newest","created_at":2.0}],""" +
                    """"next_cursor":null}"""
            val (chats, connector) = client(server(response("200 OK", first)), server(response("200 OK", last)))

            val result = chats.messages("c1")

            assertEquals(listOf(ChatMessage(Role.User, "oldest"), ChatMessage(Role.Assistant, "newest")), result)
            val second = connector.requests[1].toByteArray().decodeToString()
            val expected = "GET /v1/chats/c1/messages?limit=200&cursor=eyJ0IjoxLjB9%2B%2F%3D HTTP/1.1"
            assertTrue(second, second.contains(expected))
        }

    @Test
    fun messagesThrowWhenALaterPageFails() {
        val first =
            """{"items":[{"id":"m1","chat_id":"c1","role":"user","content":"hi","created_at":1.0}],""" +
                """"next_cursor":"next"}"""
        val (chats, _) = client(server(response("200 OK", first)), server(response("500 Internal Server Error", "{}")))

        assertThrows(IllegalStateException::class.java) { runBlocking { chats.messages("c1") } }
    }

    private fun messagePage(
        from: Int,
        count: Int,
        next: String?,
    ): String {
        val items =
            (from until from + count).joinToString(",") {
                """{"id":"m$it","chat_id":"c1","role":"user","content":"msg $it","created_at":$it.0}"""
            }
        val cursor = next?.let { "\"$it\"" } ?: "null"
        return """{"items":[$items],"next_cursor":$cursor}"""
    }

    @Test
    fun aLongChatKeepsOnlyItsNewestMessages() =
        runBlocking {
            // Paging runs to the end, keeping a sliding window of the newest 200, so the
            // transcript always ends at the latest exchange and stays bounded.
            val (chats, _) =
                client(
                    server(response("200 OK", messagePage(from = 0, count = 150, next = "p2"))),
                    server(response("200 OK", messagePage(from = 150, count = 100, next = null))),
                )

            val result = chats.messages("c1")

            assertEquals(200, result.size)
            assertEquals(ChatMessage(Role.User, "msg 50"), result.first())
            assertEquals(ChatMessage(Role.User, "msg 249"), result.last())
        }

    @Test
    fun aListThatNeverEndsFailsTheLoadInsteadOfReturningAPartialTranscript() {
        // A server that keeps handing back a cursor trips the runaway guard. Returning what was
        // read would bind the chat to a transcript that is missing its newest messages.
        val endless = Array(3) { server(response("200 OK", messagePage(from = it, count = 1, next = "again"))) }
        val connector = FakeConnector(*endless)
        val chats = TunnelingChatsClient(connector, MacPeer(MAC), maxMessagePages = 3)

        assertThrows(IllegalStateException::class.java) { runBlocking { chats.messages("c1") } }
    }

    @Test
    fun listThrowsWhenTheTunnelCannotOpen() {
        val tunnelErr = """{"id":"2","ok":false,"error":{"code":"dial_timeout","message":"x"}}"""
        val connector = FakeConnector((HELLO_OK + "\n" + tunnelErr + "\n").toByteArray())
        val chats = TunnelingChatsClient(connector, MacPeer(MAC))

        assertThrows(IllegalStateException::class.java) {
            runBlocking { chats.list() }
        }
    }
}
