// SPDX-License-Identifier: AGPL-3.0-only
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
            // With no last_activity_at (an older Mac), the sort key falls back to created_at.
            val expected =
                listOf(
                    Chat("c1", "Groceries", 2.0, "p-default", lastActivityAt = 2.0),
                    Chat("c2", null, 1.0, lastActivityAt = 1.0),
                )
            assertEquals(expected, result)
            val request = connector.lastRequest()
            assertTrue(request, request.contains("GET /v1/chats?limit=200&hidden=any HTTP/1.1"))
        }

    @Test
    fun listDrainsAllPages() =
        runBlocking {
            val first = """{"items":[{"id":"c1","created_at":3.0}],"next_cursor":"cur+1"}"""
            val last = """{"items":[{"id":"c2","created_at":2.0},{"id":"c3","created_at":1.0}],"next_cursor":null}"""
            val (chats, connector) = client(server(response("200 OK", first)), server(response("200 OK", last)))

            val result = chats.list()

            assertEquals(listOf("c1", "c2", "c3"), result.map { it.id })
            val second = connector.requests[1].toByteArray().decodeToString()
            assertTrue(second, second.contains("GET /v1/chats?limit=200&hidden=any&cursor=cur%2B1 HTTP/1.1"))
        }

    @Test
    fun listStopsAtThePageCap() =
        runBlocking {
            val endless = Array(3) { server(response("200 OK", """{"items":[{"id":"c$it"}],"next_cursor":"again"}""")) }
            val connector = FakeConnector(*endless)
            val chats = TunnelingChatsClient(connector, MacPeer(MAC), maxChatPages = 3)

            assertEquals(listOf("c0", "c1", "c2"), chats.list().map { it.id })
            assertEquals(3, connector.requests.size)
        }

    @Test
    fun listInProjectSendsTheProjectFilter() =
        runBlocking {
            // An older Mac that ignores the filter answers every chat; only the project's stay.
            val page =
                """{"items":[""" +
                    """{"id":"c1","project_id":"p 1","created_at":2.0},""" +
                    """{"id":"c2","project_id":"p2","created_at":1.0}""" +
                    """],"next_cursor":null}"""
            val (chats, connector) = client(server(response("200 OK", page)))

            val result = chats.listInProject("p 1")

            assertEquals(listOf("c1"), result.map { it.id })
            val request = connector.lastRequest()
            assertTrue(request, request.contains("GET /v1/chats?limit=200&hidden=any&project_id=p+1 HTTP/1.1"))
        }

    @Test
    fun listSendsTheHiddenFilterLiteral() =
        runBlocking {
            val empty = response("200 OK", """{"items":[],"next_cursor":null}""")
            val (chats, connector) = client(server(empty), server(empty))

            chats.list(HiddenFilter.ONLY)
            assertTrue(connector.lastRequest(), connector.lastRequest().contains("&hidden=true HTTP/1.1"))
            chats.list(HiddenFilter.EXCLUDE)
            assertTrue(connector.lastRequest(), connector.lastRequest().contains("&hidden=false HTTP/1.1"))
        }

    @Test
    fun updateSendsOnlyGivenFields() =
        runBlocking {
            val updated =
                """{"id":"c1","project_id":"p1","title":"T","created_at":2.0,"origin":"wake","hidden":false,""" +
                    """"pinned":true,"shared":false,"last_activity_at":9.5,"user_turns":3}"""
            val (chats, connector) = client(server(response("200 OK", updated)), server(response("200 OK", updated)))

            val result = chats.update("c1", pinned = true)

            assertEquals(
                Chat("c1", "T", 2.0, "p1", origin = "wake", pinned = true, lastActivityAt = 9.5, userTurns = 3),
                result,
            )
            val first = connector.requests[0].toByteArray().decodeToString()
            assertTrue(first, first.contains("PATCH /v1/chats/c1 HTTP/1.1"))
            assertEquals("""{"pinned":true}""", first.substringAfter("\r\n\r\n"))

            chats.update("c1", hidden = false, shared = true, projectId = "p2")
            val second = connector.lastRequest().substringAfter("\r\n\r\n")
            assertEquals("""{"hidden":false,"shared":true,"project_id":"p2"}""", second)
        }

    @Test
    fun updateThrowsWhenTheMacRefuses() {
        val (chats, _) = client(server(response("409 Conflict", """{"error":{"code":"chat_not_in_project"}}""")))

        assertThrows(IllegalStateException::class.java) { runBlocking { chats.update("c1", shared = true) } }
    }

    @Test
    fun warmPostsTheWarmPathWithNoBody() =
        runBlocking {
            val (chats, connector) = client(server(noContent("202 Accepted")))

            val result = chats.warm("c1")

            assertEquals(Unit, result)
            assertEquals(1, connector.requests.size)
            // The stream starts with the hello and tunnel.open control frames; the HTTP request follows.
            val request = connector.lastRequest().let { it.substring(it.indexOf("POST ")) }
            assertTrue(request, request.startsWith("POST /v1/chats/c1/warm HTTP/1.1\r\n"))
            assertTrue(request, !request.contains("Content-Length") && !request.contains("Content-Type"))
            assertEquals("", request.substringAfter("\r\n\r\n"))
        }

    @Test
    fun warmSwallowsANon2xxAfterSendingTheRequest() =
        runBlocking {
            val notFound = response("404 Not Found", """{"error":{"code":"chat_not_found"}}""")
            val (chats, connector) = client(server(notFound))

            val result = chats.warm("gone")

            assertEquals(Unit, result)
            assertEquals(1, connector.requests.size)
            val sent = connector.lastRequest()
            assertTrue(sent, sent.contains("\nPOST /v1/chats/gone/warm HTTP/1.1\r\n"))
        }

    @Test
    fun warmSwallowsATransportFaultAfterTryingToDial() =
        runBlocking {
            val tunnelErr = """{"id":"2","ok":false,"error":{"code":"dial_timeout","message":"x"}}"""
            val connector = FakeConnector((HELLO_OK + "\n" + tunnelErr + "\n").toByteArray())

            val result = TunnelingChatsClient(connector, MacPeer(MAC)).warm("c1")

            assertEquals(Unit, result)
            assertEquals(1, connector.requests.size)
            // The tunnel never opened, so no HTTP request line was written.
            assertTrue(connector.lastRequest(), !connector.lastRequest().contains("POST /v1/chats"))
        }

    @Test
    fun updateWithNothingToChangeIsRefusedBeforeAnyRequest() {
        val connector = FakeConnector()
        val chats = TunnelingChatsClient(connector, MacPeer(MAC))

        // `{}` would clear the chat's title (data-and-rest.md 4.8), so it must never be sent.
        assertThrows(IllegalArgumentException::class.java) { runBlocking { chats.update("c1") } }
        assertEquals(0, connector.requests.size)
    }

    @Test
    fun hidingAChatIsRefusedBeforeAnyRequest() {
        val connector = FakeConnector()
        val chats = TunnelingChatsClient(connector, MacPeer(MAC))

        assertThrows(IllegalArgumentException::class.java) { runBlocking { chats.update("c1", hidden = true) } }
        assertThrows(IllegalArgumentException::class.java) {
            runBlocking { chats.update("c1", pinned = true, hidden = true) }
        }
        assertEquals(0, connector.requests.size)
    }

    @Test
    fun unknownFieldsIgnored() =
        runBlocking {
            val page =
                """{"items":[{"id":"c1","title":"A","future_field":{"x":1},"created_at":4.0,""" +
                    """"hidden":true,"origin":"wake","user_turns":2,"last_activity_at":6.0}],""" +
                    """"next_cursor":null,"total":99}"""
            val (chats, _) = client(server(response("200 OK", page)))

            val result = chats.list().single()

            val expected = Chat("c1", "A", 4.0, origin = "wake", hidden = true, lastActivityAt = 6.0, userTurns = 2)
            assertEquals(expected, result)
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
    fun clearingATitleSendsAnExplicitNull() =
        runBlocking {
            val (chats, connector) = client(server(response("200 OK", """{"id":"c1"}""")))

            chats.rename("c1", "  ")

            assertEquals("""{"title":null}""", connector.lastRequest().substringAfter("\r\n\r\n"))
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
    fun messagesMapsActivityOntoAssistantMessages() =
        runBlocking {
            val page =
                """{"items":[""" +
                    """{"role":"user","content":"hi"},""" +
                    """{"role":"assistant","content":"hello","activity":[""" +
                    """{"id":"tool_0_0","kind":"tool","state":"done","label":"Searched the web",""" +
                    """"tool":"web_search","started_at":1.5,"ended_at":2.5,"summary":"3 results","detail":"d"},""" +
                    """{"id":"served","kind":"served","state":"done",""" +
                    """"label":"Answered by test-model:1b on your Mac"}""" +
                    """]}],"next_cursor":null}"""
            val (chats, _) = client(server(response("200 OK", page)))

            val result = chats.messages("c1")

            assertEquals(
                listOf(
                    ActivityItem(
                        "tool_0_0",
                        ActivityKind.Tool,
                        ActivityState.Done,
                        "Searched the web",
                        tool = "web_search",
                        startedAt = 1.5,
                        endedAt = 2.5,
                        summary = "3 results",
                        detail = "d",
                    ),
                    ActivityItem.served("Answered by test-model:1b on your Mac"),
                ),
                result[1].activity,
            )
        }

    @Test
    fun messagesWithoutActivityHaveAnEmptyList() =
        runBlocking {
            val page =
                """{"items":[""" +
                    """{"role":"assistant","content":"a"},""" +
                    """{"role":"assistant","content":"b","activity":null}""" +
                    """],"next_cursor":null}"""
            val (chats, _) = client(server(response("200 OK", page)))

            assertEquals(listOf(emptyList<ActivityItem>(), emptyList()), chats.messages("c1").map { it.activity })
        }

    @Test
    fun messagesDropsActivityOnUserMessages() =
        runBlocking {
            val page =
                """{"items":[{"role":"user","content":"hi","activity":[""" +
                    """{"id":"served","kind":"served","state":"done","label":"x"}]}],"next_cursor":null}"""
            val (chats, _) = client(server(response("200 OK", page)))

            assertEquals(emptyList<ActivityItem>(), chats.messages("c1").single().activity)
        }

    @Test
    fun messagesToleratesUnknownKindsAndStates() =
        runBlocking {
            val page =
                """{"items":[{"role":"assistant","content":"a","activity":[""" +
                    """{"id":"x1","kind":"hologram","state":"paused","label":"Odd","extra":1},""" +
                    """{"id":"","kind":"tool","state":"done","label":"no id"},""" +
                    """{"id":"served","kind":"served","state":"done","label":"Done"}""" +
                    """]}],"next_cursor":null}"""
            val (chats, _) = client(server(response("200 OK", page)))

            val activity = chats.messages("c1").single().activity

            assertEquals(
                listOf(
                    ActivityItem("x1", ActivityKind.Unknown, ActivityState.Unknown, "Odd"),
                    ActivityItem.served("Done"),
                ),
                activity,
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
    fun aRefusedListingThrowsTheTypedErrorWithItsStatus() {
        val envelope = """{"error":{"message":"busy","type":"server_error","param":null,"code":"busy_retry"}}"""
        val (chats, _) = client(server(response("503 Service Unavailable", envelope)))

        val refused = assertThrows(RestHttpException::class.java) { runBlocking { chats.list() } }

        assertEquals(503, refused.status)
        assertEquals("busy_retry", refused.errorCode)
    }

    @Test
    fun aReplyWithNoStatusIsNotARefusal() {
        // The tunnel opened, then closed before the Mac said anything: nothing was refused.
        val (chats, _) = client(server(""))

        val failure = assertThrows(IllegalStateException::class.java) { runBlocking { chats.list() } }

        assertTrue(failure.toString(), failure !is RestHttpException)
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
