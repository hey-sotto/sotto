// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools.control

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Test
import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
import java.io.IOException

/**
 * Framing conformance for [ControlFrames], the Kotlin counterpart of `sidecar/src/appctrl.rs`
 * `write_frame`/`read_frame` (docs/specs/tools.md section 3.1): a 4-byte big-endian length,
 * a 1 MiB ceiling refused before allocation, a clean end of stream between frames, and
 * bodies that carry embedded newlines verbatim (this is not NDJSON).
 */
class ControlFramesTest {
    @Test
    fun writesABigEndianLengthPrefix() {
        val out = ByteArrayOutputStream()
        ControlFrames.writeFrame(out, byteArrayOf(1, 2, 3))
        val bytes = out.toByteArray()
        // 4-byte BE length 3, then the payload.
        assertArrayEquals(byteArrayOf(0, 0, 0, 3, 1, 2, 3), bytes)
    }

    @Test
    fun roundTripsAFrameWithAnEmbeddedNewline() {
        val payload = "{\"type\":\"tool.result\"}\nwith an embedded newline".toByteArray()
        val out = ByteArrayOutputStream()
        ControlFrames.writeFrame(out, payload)

        val input = ByteArrayInputStream(out.toByteArray())
        val got = ControlFrames.readFrame(input)
        assertArrayEquals(payload, got)
        // The next read after the single frame is a clean end of stream.
        assertNull(ControlFrames.readFrame(input))
    }

    @Test
    fun readsTwoFramesBackToBack() {
        val out = ByteArrayOutputStream()
        ControlFrames.writeFrame(out, "first".toByteArray())
        ControlFrames.writeFrame(out, "second".toByteArray())

        val input = ByteArrayInputStream(out.toByteArray())
        assertEquals("first", ControlFrames.readFrame(input)!!.decodeToString())
        assertEquals("second", ControlFrames.readFrame(input)!!.decodeToString())
        assertNull(ControlFrames.readFrame(input))
    }

    @Test
    fun writingPastTheCeilingIsRefused() {
        val out = ByteArrayOutputStream()
        val payload = ByteArray(ControlFrames.MAX_CTRL_FRAME + 1)
        assertThrows(IOException::class.java) { ControlFrames.writeFrame(out, payload) }
    }

    @Test
    fun aLengthPrefixPastTheCeilingIsRejected() {
        // A peer that claims a frame larger than 1 MiB must be refused before allocation.
        val claim = ControlFrames.MAX_CTRL_FRAME + 1
        val prefix =
            byteArrayOf(
                (claim ushr 24).toByte(),
                (claim ushr 16).toByte(),
                (claim ushr 8).toByte(),
                claim.toByte(),
            )
        val input = ByteArrayInputStream(prefix)
        assertThrows(IOException::class.java) { ControlFrames.readFrame(input) }
    }

    @Test
    fun encodesAndFramesAControlMessageRoundTrip() {
        val message =
            ControlMessage.CapsReport(id = "m", ts = 1.0, granted = listOf("sms"), shizuku = false)
        val out = ByteArrayOutputStream()
        ControlFrames.writeFrame(out, ControlCodec.encode(message))

        val input = ByteArrayInputStream(out.toByteArray())
        val decoded = ControlCodec.decode(ControlFrames.readFrame(input)!!)
        assertEquals(message, decoded)
    }
}
