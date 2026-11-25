// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.projects

import com.doyledit.sotto.chat.RestHttpException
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
private const val BLANK = "\r\n\r\n"

/** Drives the project and notes REST client against an in-memory sidecar, no network. */
class TunnelingProjectsRestClientTest {
    private class FakeConnector(private vararg val servers: ByteArray) : SidecarConnector {
        val requests = mutableListOf<ByteArrayOutputStream>()
        private var index = 0

        override suspend fun open(): DuplexStream {
            val sent = ByteArrayOutputStream()
            requests += sent
            return DuplexStream(ByteArrayInputStream(servers[index++]), sent)
        }

        fun request(n: Int = requests.size - 1): String = requests[n].toByteArray().decodeToString()
    }

    private fun response(
        status: String,
        body: String,
    ): String =
        "HTTP/1.1 $status\r\nContent-Type: application/json\r\n" +
            "Content-Length: ${body.toByteArray().size}\r\nConnection: close\r\n\r\n$body"

    private val noContent = "HTTP/1.1 204 No Content\r\nConnection: close\r\n\r\n"

    private fun server(http: String): ByteArray = (HELLO_OK + "\n" + TUNNEL_OK + "\n" + http).toByteArray()

    private fun client(vararg servers: ByteArray): Pair<TunnelingProjectsRestClient, FakeConnector> {
        val connector = FakeConnector(*servers)
        return TunnelingProjectsRestClient(connector, MacPeer(MAC)) to connector
    }

    private val project =
        """{"id":"p1","name":"Trips","instructions":"Be brief.","is_default":false,"created_at":1.0}"""

    @Test
    fun listDrainsAllPages() =
        runBlocking {
            val first = """{"items":[{"id":"d","name":"Default","is_default":true}],"next_cursor":"c2"}"""
            val last = """{"items":[$project],"next_cursor":null}"""
            val (projects, connector) = client(server(response("200 OK", first)), server(response("200 OK", last)))

            val result = projects.list()

            assertEquals(
                listOf(ProjectInfo("d", "Default", null, true), ProjectInfo("p1", "Trips", "Be brief.", false)),
                result,
            )
            assertTrue(connector.request(0), connector.request(0).contains("GET /v1/projects?limit=200 HTTP/1.1"))
            val second = connector.request(1)
            assertTrue(second, second.contains("GET /v1/projects?limit=200&cursor=c2 HTTP/1.1"))
        }

    @Test
    fun findReadsOneProjectAndAnUnknownOneIsNull() =
        runBlocking {
            val unknown =
                """{"error":{"message":"unknown project: gone","type":"not_found","param":"project_id",""" +
                    """"code":"not_found"}}"""
            val (projects, connector) =
                client(server(response("200 OK", project)), server(response("404 Not Found", unknown)))

            assertEquals(ProjectInfo("p1", "Trips", "Be brief.", false), projects.find("p1"))
            assertEquals(null, projects.find("gone"))
            assertTrue(connector.request(0), connector.request(0).contains("GET /v1/projects/p1 HTTP/1.1"))
        }

    @Test
    fun findThrowsWhenTheMacRefusesForAnotherReason() {
        val (projects, _) = client(server(response("500 Internal Server Error", "{}")))

        val refused = assertThrows(RestHttpException::class.java) { runBlocking { projects.find("p1") } }

        assertEquals(500, refused.status)
    }

    @Test
    fun aRefusedListingCarriesItsStatus() {
        val (projects, _) = client(server(response("500 Internal Server Error", "{}")))

        val refused = assertThrows(RestHttpException::class.java) { runBlocking { projects.list() } }

        assertEquals(500, refused.status)
        assertEquals("the Mac rejected the projects listing (HTTP 500)", refused.message)
    }

    @Test
    fun aReplyWithNoStatusIsAnUnreachableMacNotARefusal() {
        val (projects, _) = client(server(""), server(""))

        val listing = assertThrows(IllegalStateException::class.java) { runBlocking { projects.list() } }
        val notes = assertThrows(IllegalStateException::class.java) { runBlocking { projects.notes("p1") } }

        assertTrue(listing.toString(), listing !is RestHttpException)
        assertTrue(notes.toString(), notes !is RestHttpException)
    }

    @Test
    fun createRenameAndInstructionsSendTheRightRequests() =
        runBlocking {
            val (projects, connector) =
                client(
                    server(response("201 Created", project)),
                    server(response("200 OK", project)),
                    server(response("200 OK", project)),
                    server(response("200 OK", project)),
                )

            assertEquals("p1", projects.create("Trips").id)
            projects.rename("p1", "Journeys")
            projects.setInstructions("p1", "Be terse.")
            projects.setInstructions("p1", null)

            assertTrue(connector.request(0), connector.request(0).contains("POST /v1/projects HTTP/1.1"))
            assertEquals("""{"name":"Trips"}""", connector.request(0).substringAfter(BLANK))
            assertTrue(connector.request(1), connector.request(1).contains("PATCH /v1/projects/p1 HTTP/1.1"))
            assertEquals("""{"name":"Journeys"}""", connector.request(1).substringAfter(BLANK))
            assertEquals("""{"instructions":"Be terse."}""", connector.request(2).substringAfter(BLANK))
            assertEquals("""{"instructions":null}""", connector.request(3).substringAfter(BLANK))
        }

    @Test
    fun deleteSendsADelete() =
        runBlocking {
            val (projects, connector) = client(server(noContent))

            projects.delete("p1")

            assertTrue(connector.request(), connector.request().contains("DELETE /v1/projects/p1 HTTP/1.1"))
        }

    @Test
    fun deleteThrowsWhenTheProjectIsUnknown() {
        val (projects, _) = client(server(response("404 Not Found", "{}")))

        assertThrows(IllegalStateException::class.java) { runBlocking { projects.delete("missing") } }
    }

    @Test
    fun notesDecodeTitleAndMeter() =
        runBlocking {
            val body =
                """{"notes":[""" +
                    """{"id":"n1","project_id":"p1","chat_id":"c1","chat_title":"Launch",""" +
                    """"content":"Moved to June.",""" +
                    """"created_at":5.0,"updated_at":6.0,"owner_edited":true},""" +
                    """{"id":"n2","project_id":"p1","chat_id":null,"chat_title":null,"content":"No source.",""" +
                    """"created_at":7.0,"updated_at":7.0,"owner_edited":false}""" +
                    """],"tokens_used":41,"token_cap":600}"""
            val (projects, connector) = client(server(response("200 OK", body)))

            val view = projects.notes("p1")

            assertEquals(41, view.tokensUsed)
            assertEquals(600, view.tokenCap)
            assertEquals(NoteInfo("n1", "c1", "Launch", "Moved to June.", true, 5.0), view.notes[0])
            assertEquals(NoteInfo("n2", null, null, "No source.", false, 7.0), view.notes[1])
            assertTrue(connector.request(), connector.request().contains("GET /v1/projects/p1/notes HTTP/1.1"))
        }

    @Test
    fun aNotes404CarriesTheErrorEnvelope() {
        val envelope =
            """{"error":{"message":"unknown project: p1","type":"not_found","param":"project_id","code":"not_found"}}"""
        // An older Sotto Mac answers a route it does not have with its own envelope: the type is
        // not_found too, but the code is null. Only the code tells the two apart.
        val olderSotto =
            """{"error":{"message":"Not Found","type":"not_found","param":null,"code":null}}"""
        val (projects, _) =
            client(
                server(response("404 Not Found", envelope)),
                server(response("404 Not Found", """{"detail":"Not Found"}""")),
                server(response("404 Not Found", olderSotto)),
            )

        val unknown = assertThrows(RestHttpException::class.java) { runBlocking { projects.notes("p1") } }
        val missingRoute = assertThrows(RestHttpException::class.java) { runBlocking { projects.notes("p1") } }
        val olderMac = assertThrows(RestHttpException::class.java) { runBlocking { projects.notes("p1") } }

        assertEquals(404, unknown.status)
        assertEquals("not_found", unknown.errorCode)
        assertEquals("project_id", unknown.param)
        assertTrue(unknown.isUnknownProject)
        assertEquals(404, missingRoute.status)
        assertEquals(null, missingRoute.errorCode)
        assertEquals(false, missingRoute.isUnknownProject)
        assertEquals(404, olderMac.status)
        assertEquals(null, olderMac.errorCode)
        assertEquals(false, olderMac.isUnknownProject)
    }

    @Test
    fun anUnknownNoteIsNotAnUnknownProject() {
        val envelope =
            """{"error":{"message":"unknown note: n1","type":"not_found","param":"note_id","code":"not_found"}}"""
        val (projects, _) = client(server(response("404 Not Found", envelope)))

        val failure = assertThrows(RestHttpException::class.java) { runBlocking { projects.deleteNote("n1") } }

        assertEquals(false, failure.isUnknownProject)
    }

    @Test
    fun editAndDeleteANote() =
        runBlocking {
            val note = """{"id":"n1","project_id":"p1","chat_id":null,"content":"Fixed at 10k.","owner_edited":true}"""
            val (projects, connector) = client(server(response("200 OK", note)), server(noContent))

            val edited = projects.editNote("n1", "Fixed at 10k.")
            projects.deleteNote("n1")

            assertTrue(edited.ownerEdited)
            assertTrue(connector.request(0), connector.request(0).contains("PATCH /v1/notes/n1 HTTP/1.1"))
            assertEquals("""{"content":"Fixed at 10k."}""", connector.request(0).substringAfter(BLANK))
            assertTrue(connector.request(1), connector.request(1).contains("DELETE /v1/notes/n1 HTTP/1.1"))
        }

    @Test
    fun unknownFieldsIgnored() =
        runBlocking {
            val page =
                """{"items":[{"id":"p1","name":"Trips","tool_overrides":{"web_search":true},""" +
                    """"memory_overrides":{},"future":[1,2]}],"next_cursor":null,"extra":1}"""
            val (projects, _) = client(server(response("200 OK", page)))

            assertEquals(listOf(ProjectInfo("p1", "Trips")), projects.list())
        }

    @Test
    fun missingOptionalFieldsDecodeToDefaults() =
        runBlocking {
            val projectPage = """{"items":[{"id":"p1","name":"Bare"}]}"""
            val notes = """{"notes":[{"id":"n1","content":"Just text."}]}"""
            val note = """{"id":"n1","content":"Edited."}"""
            val (projects, _) =
                client(
                    server(response("200 OK", projectPage)),
                    server(response("200 OK", notes)),
                    server(response("200 OK", note)),
                )

            assertEquals(listOf(ProjectInfo("p1", "Bare", null, false)), projects.list())
            assertEquals(NotesView(listOf(NoteInfo("n1", content = "Just text.")), 0, 0), projects.notes("p1"))
            assertEquals(NoteInfo("n1", content = "Edited."), projects.editNote("n1", "Edited."))
        }

    @Test
    fun anUnpairedPhoneRefusesEveryCallAsUnpaired() {
        // The listing too: an empty one would read as "every project was deleted".
        val projects = PairingAwareProjectsRestClient("/tmp/sidecar.sock", macPeer = { null })

        assertThrows(MacNotPairedException::class.java) { runBlocking { projects.list() } }
        assertThrows(MacNotPairedException::class.java) { runBlocking { projects.find("p1") } }
        assertThrows(MacNotPairedException::class.java) { runBlocking { projects.notes("p1") } }
        assertThrows(MacNotPairedException::class.java) { runBlocking { projects.create("x") } }
    }
}
