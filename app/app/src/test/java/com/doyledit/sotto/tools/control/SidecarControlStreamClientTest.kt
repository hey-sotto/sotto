// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools.control

import com.doyledit.sotto.transport.DuplexStream
import com.doyledit.sotto.transport.SidecarConnector
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
import java.io.IOException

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

    private fun frameBytes(body: ByteArray): ByteArray {
        val out = ByteArrayOutputStream()
        ControlFrames.writeFrame(out, body)
        return out.toByteArray()
    }

    @Test
    fun receiveSkipsAnUnknownFrameAndStillDeliversTheNextInvoke() =
        runBlocking {
            // [unknown future-type frame][tool.invoke frame]: the unknown type must not tear the
            // stream down; the following tool.invoke is still delivered, then EOF surfaces as null.
            val unknown = """{"type":"tool.future","v":1,"id":"m0","turn_id":"t","ts":1.0}""".toByteArray()
            val invoke =
                ControlMessage.ToolInvoke(
                    id = "m1",
                    turnId = "t",
                    ts = 2.0,
                    invocationId = "call_1",
                    tool = "set_timer",
                    arguments = buildJsonObject { put("duration_seconds", 30) },
                    risk = Risk.LOW,
                    requiresConfirmation = false,
                    summary = "Set a 30s timer",
                )
            val bytes = frameBytes(unknown) + frameBytes(ControlCodec.encode(invoke))
            val stream = FramedControlStream(DuplexStream(ByteArrayInputStream(bytes), ByteArrayOutputStream()))

            assertEquals(invoke, stream.receive())
            assertNull(stream.receive())
        }

    @Test
    fun receiveThrowsOnATruncatedFrameBody() {
        // A length prefix that promises more bytes than the stream holds is a transport fault and
        // must tear the stream down, not be skipped like an unknown type.
        val body = """{"type":"turn.cancel","id":"m","turn_id":"t","ts":1.0,"reason":"timeout"}"""
        val full = frameBytes(body.toByteArray())
        val truncated = full.copyOf(full.size - 4)
        val stream = FramedControlStream(DuplexStream(ByteArrayInputStream(truncated), ByteArrayOutputStream()))

        assertThrows(IOException::class.java) {
            runBlocking { stream.receive() }
        }
    }
}
