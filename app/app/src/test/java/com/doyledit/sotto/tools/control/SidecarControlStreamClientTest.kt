// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools.control

import com.doyledit.sotto.transport.DuplexStream
import com.doyledit.sotto.transport.SidecarConnector
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream

/**
 * Unit tests for [SidecarControlStreamClient], the dialer that opens the tool-control stream
 * (docs/specs/tools.md section 3.1, transport spec 2.2). The key correctness property: the
 * NDJSON `control.open` reply is read without consuming past its newline, so the first raw
 * control frame that follows is still available to the framed stream (a BufferedReader would
 * swallow it).
 */
class SidecarControlStreamClientTest {
    private class FakeConnector(private val inputBytes: ByteArray) : SidecarConnector {
        val sent = ByteArrayOutputStream()

        override suspend fun open(): DuplexStream = DuplexStream(ByteArrayInputStream(inputBytes), sent)
    }

    private fun okLineThenFrame(
        result: String,
        frame: ControlMessage,
    ): ByteArray {
        val line = """{"id":"1","ok":true,"result":$result}""" + "\n"
        val body = ByteArrayOutputStream()
        ControlFrames.writeFrame(body, ControlCodec.encode(frame))
        return line.toByteArray() + body.toByteArray()
    }

    @Test
    fun opensAndLeavesTheFirstFrameReadable() =
        runBlocking {
            val caps = ControlMessage.CapsReport(id = "m", ts = 1.0, granted = listOf("sms"), shizuku = true)
            val connector = FakeConnector(okLineThenFrame("""{"node_id":"mac1","direct":true}""", caps))
            val client = SidecarControlStreamClient(connector, ioDispatcher = Dispatchers.Unconfined)

            val opened = client.open("mac1")
            assertTrue(opened.direct)

            // The frame after the NDJSON line was not swallowed by the reply read.
            assertEquals(caps, opened.stream.receive())

            val request = connector.sent.toByteArray().decodeToString()
            assertTrue(request.contains("\"method\":\"control.open\""))
            assertTrue(request.contains("mac1"))
            assertTrue(request.contains(SidecarControlStreamClient.CTRL_ALPN))
        }

    @Test
    fun throwsWhenTheSidecarRejectsTheOpen() {
        val connector =
            FakeConnector(
                ("""{"id":"1","ok":false,"error":{"code":"peer_not_allowed","message":"not paired"}}""" + "\n")
                    .toByteArray(),
            )
        val client = SidecarControlStreamClient(connector, ioDispatcher = Dispatchers.Unconfined)

        val error =
            assertThrows(ControlStreamException::class.java) {
                runBlocking { client.open("mac1") }
            }
        assertTrue(error.message!!.contains("not paired"))
    }
}
