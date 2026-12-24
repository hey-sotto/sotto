// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.macstt

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.ByteArrayOutputStream
import java.io.File

/**
 * The phone half of the wire-format check. `phone-framed.opus` in the recognizer's fixtures is the
 * packets of `speech.opus` framed by [OggOpusWriter] with a fixed serial and pre-skip. This test
 * rebuilds the stream and demands the same bytes, so a change to the phone's framing fails here;
 * the recognizer's `test_phone_framing.py` decodes the same file through the Mac's real request
 * path, so a change the Mac cannot read fails there.
 *
 * To rewrite the file after a deliberate framing change, run this test with
 * `SOTTO_REGEN_FIXTURE=1` in the environment and commit the result.
 */
class PhoneFramedFixtureTest {
    private val fixtures = File("../../server/stt/recognizer/tests/fixtures")

    /** The Opus packets of an Ogg Opus file whose pages each hold whole packets (the two header pages skipped). */
    private fun packetsOf(stream: ByteArray): List<ByteArray> {
        val packets = mutableListOf<ByteArray>()
        var pos = 0
        var pageIndex = 0
        while (pos < stream.size) {
            assertEquals("OggS", String(stream, pos, 4, Charsets.US_ASCII))
            val page = pagePackets(stream, pos)
            if (pageIndex >= 2) packets += page.first
            pos = page.second
            pageIndex++
        }
        return packets
    }

    /** The packets of the page at [pos] and the offset after it. */
    private fun pagePackets(
        stream: ByteArray,
        pos: Int,
    ): Pair<List<ByteArray>, Int> {
        val segments = stream[pos + 26].toInt() and 0xFF
        var at = pos + 27 + segments
        val packets = mutableListOf<ByteArray>()
        var length = 0
        for (s in 0 until segments) {
            val size = stream[pos + 27 + s].toInt() and 0xFF
            length += size
            if (size < 255) {
                packets += stream.copyOfRange(at, at + length)
                at += length
                length = 0
            }
        }
        assertEquals("a packet crosses a page", 0, length)
        return packets to at
    }

    private fun framed(packets: List<ByteArray>): ByteArray {
        val out = ByteArrayOutputStream()
        val writer = OggOpusWriter(serial = SERIAL, preSkip = PRE_SKIP) { out.write(it) }
        packets.forEach { writer.addPacket(it) }
        writer.close()
        return out.toByteArray()
    }

    @Test
    fun theFixtureIsExactlyWhatThePhoneWriterProducesFromTheSpeechPackets() {
        val packets = packetsOf(File(fixtures, "speech.opus").readBytes())
        assertTrue("no packets read", packets.size > 50)
        assertTrue(packets.all { OpusPacket.samplesAt48k(it) == SAMPLES_20_MS })
        val built = framed(packets)
        val target = File(fixtures, "phone-framed.opus")
        if (System.getenv("SOTTO_REGEN_FIXTURE") == "1") target.writeBytes(built)
        assertArrayEquals(target.readBytes(), built)
    }

    @Test
    fun theFixtureCarriesTheDocumentedHeader() {
        val bytes = File(fixtures, "phone-framed.opus").readBytes()
        val head = bytes.copyOfRange(28, 28 + 19)
        assertEquals("OpusHead", String(head, 0, 8, Charsets.US_ASCII))
        assertEquals(1, head[8].toInt())
        assertEquals(1, head[9].toInt())
        assertEquals(PRE_SKIP, (head[10].toInt() and 0xFF) or ((head[11].toInt() and 0xFF) shl 8))
        assertEquals(16_000, (0 until 4).sumOf { (head[12 + it].toInt() and 0xFF) shl (8 * it) })
        assertEquals(0, head[18].toInt())
        assertTrue(String(bytes, Charsets.ISO_8859_1).contains("OpusTags"))
        assertEquals(0x04, lastPageType(bytes))
    }

    private fun lastPageType(bytes: ByteArray): Int {
        var pos = 0
        var type = 0
        while (pos < bytes.size) {
            type = bytes[pos + 5].toInt()
            val segments = bytes[pos + 26].toInt() and 0xFF
            val payload = (0 until segments).sumOf { bytes[pos + 27 + it].toInt() and 0xFF }
            pos += 27 + segments + payload
        }
        return type
    }

    private companion object {
        const val SERIAL = 0x534F5454
        const val PRE_SKIP = 312
        const val SAMPLES_20_MS = 960
    }
}
