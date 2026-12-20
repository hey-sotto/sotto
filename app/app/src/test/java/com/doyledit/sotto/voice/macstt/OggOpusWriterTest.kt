// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.macstt

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.ByteArrayOutputStream
import java.nio.ByteBuffer
import java.nio.ByteOrder

class OggOpusWriterTest {
    /** The fixed fields of a parsed Ogg page header. */
    private class PageHeader(
        val type: Int,
        val granule: Long,
        val serial: Int,
        val sequence: Int,
        val lacing: List<Int>,
    )

    /** One parsed Ogg page. */
    private class Page(
        header: PageHeader,
        val payload: ByteArray,
        val crcOk: Boolean,
    ) {
        val type = header.type
        val granule = header.granule
        val serial = header.serial
        val sequence = header.sequence
        val lacing = header.lacing
    }

    /** A bitwise Ogg CRC (poly 0x04C11DB7, init 0, no reflection, no final xor), independent of the writer's table. */
    private fun oggCrc(data: ByteArray): Int {
        var crc = 0
        for (b in data) {
            crc = crc xor ((b.toInt() and 0xFF) shl 24)
            repeat(8) { crc = if (crc < 0) (crc shl 1) xor 0x04C11DB7 else crc shl 1 }
        }
        return crc
    }

    private fun parse(stream: ByteArray): List<Page> {
        val pages = mutableListOf<Page>()
        var pos = 0
        while (pos < stream.size) {
            assertEquals("OggS", String(stream, pos, 4, Charsets.US_ASCII))
            val header = ByteBuffer.wrap(stream, pos, 27).order(ByteOrder.LITTLE_ENDIAN)
            assertEquals(0, stream[pos + 4].toInt())
            val type = stream[pos + 5].toInt()
            val granule = header.getLong(pos + 6)
            val serial = header.getInt(pos + 14)
            val sequence = header.getInt(pos + 18)
            val crc = header.getInt(pos + 22)
            val segments = stream[pos + 26].toInt() and 0xFF
            val lacing = (0 until segments).map { stream[pos + 27 + it].toInt() and 0xFF }
            val headerSize = 27 + segments
            val size = lacing.sum()
            val total = headerSize + size
            val whole = stream.copyOfRange(pos, pos + total)
            whole[22] = 0
            whole[23] = 0
            whole[24] = 0
            whole[25] = 0
            val payload = stream.copyOfRange(pos + headerSize, pos + total)
            pages += Page(PageHeader(type, granule, serial, sequence, lacing), payload, oggCrc(whole) == crc)
            pos += total
        }
        return pages
    }

    private fun write(
        packets: List<ByteArray>,
        packetsPerPage: Int = 5,
        preSkip: Int = 312,
    ): ByteArray {
        val out = ByteArrayOutputStream()
        val writer =
            OggOpusWriter(serial = 0x01020304, preSkip = preSkip, packetsPerPage = packetsPerPage) { out.write(it) }
        packets.forEach { writer.addPacket(it) }
        writer.close()
        return out.toByteArray()
    }

    /** A 20 ms CELT packet (TOC 0xF8: config 31, mono, one frame) of [size] bytes in total. */
    private fun packet(
        size: Int,
        fill: Int = 0x11,
    ) = ByteArray(size) { fill.toByte() }.also { it[0] = 0xF8.toByte() }

    @Test
    fun theFirstPageIsTheOpusHeadWithBosAndExactFields() {
        val pages = parse(write(emptyList()))
        val head = pages[0]
        assertEquals(0x02, head.type)
        assertEquals(0L, head.granule)
        assertEquals(0x01020304, head.serial)
        assertEquals(0, head.sequence)
        assertEquals(listOf(19), head.lacing)
        val expected =
            ByteBuffer.allocate(19).order(ByteOrder.LITTLE_ENDIAN)
                .put("OpusHead".toByteArray()).put(1).put(1).putShort(312).putInt(16000).putShort(0).put(0).array()
        assertArrayEquals(expected, head.payload)
    }

    @Test
    fun theSecondPageIsTheOpusTagsWithNoCommentsAndGranuleZero() {
        val tags = parse(write(emptyList()))[1]
        assertEquals(0x00, tags.type)
        assertEquals(0L, tags.granule)
        assertEquals(1, tags.sequence)
        val vendor = "sotto".toByteArray()
        val expected =
            ByteBuffer.allocate(8 + 4 + vendor.size + 4).order(ByteOrder.LITTLE_ENDIAN)
                .put("OpusTags".toByteArray()).putInt(vendor.size).put(vendor).putInt(0).array()
        assertArrayEquals(expected, tags.payload)
    }

    @Test
    fun anEmptyStreamEndsWithAnEosPageOfZeroSegments() {
        val pages = parse(write(emptyList()))
        assertEquals(3, pages.size)
        assertEquals(0x04, pages[2].type)
        assertEquals(emptyList<Int>(), pages[2].lacing)
        assertEquals(2, pages[2].sequence)
    }

    @Test
    fun twelvePacketsMakeThreePagesOfFiveFiveTwoWithGranulesAt48kHz() {
        val pages = parse(write(List(12) { packet(40) }))
        val audio = pages.drop(2)
        assertEquals(listOf(5, 5, 2), audio.map { it.lacing.size })
        assertEquals(listOf(4800L, 9600L, 11520L), audio.map { it.granule })
        assertEquals(listOf(2, 3, 4), audio.map { it.sequence })
        assertEquals(listOf(0x00, 0x00, 0x04), audio.map { it.type })
    }

    @Test
    fun aFullPageIsFlushedAsTheFifthPacketArrivesNotOnClose() {
        val out = ByteArrayOutputStream()
        val writer = OggOpusWriter(serial = 1) { out.write(it) }
        repeat(4) { writer.addPacket(packet(30)) }
        val beforeFifth = parse(out.toByteArray()).size
        writer.addPacket(packet(30))
        assertEquals(2, beforeFifth)
        assertEquals(3, parse(out.toByteArray()).size)
    }

    @Test
    fun everyPageCarriesAValidCrc() {
        val pages = parse(write(List(11) { packet(30 + it) }))
        assertTrue(pages.all { it.crcOk })
    }

    @Test
    fun aPacketOver255BytesLacesAcross255ThenTheRemainder() {
        val pages = parse(write(listOf(packet(600))))
        assertEquals(listOf(255, 255, 90), pages[2].lacing)
    }

    @Test
    fun aPacketOfExactly255BytesEndsWithAZeroLacingValue() {
        val pages = parse(write(listOf(packet(255))))
        assertEquals(listOf(255, 0), pages[2].lacing)
    }

    @Test
    fun theGranuleFollowsTheTocDurationOfEachPacket() {
        // TOC 0xF8: CELT 20 ms code 0 is 960; 0xE0: CELT 2.5 ms (config 28) is 120;
        // 0xFB: 20 ms code 3 with 3 frames is 2880.
        val twenty = byteArrayOf(0xF8.toByte(), 1)
        val short = byteArrayOf(0xE0.toByte(), 1)
        val three = byteArrayOf(0xFB.toByte(), 3, 1)
        val pages = parse(write(listOf(twenty, short, three), packetsPerPage = 3))
        assertEquals(960L + 120L + 2880L, pages[2].granule)
    }

    @Test
    fun aPacketsPerPageOfOneFlushesEveryPacket() {
        val pages = parse(write(List(3) { packet(20) }, packetsPerPage = 1))
        assertEquals(listOf(960L, 1920L, 2880L, 2880L), pages.drop(2).map { it.granule })
        assertEquals(0x04, pages.last().type)
    }

    @Test
    fun closingTwiceWritesNothingMore() {
        val out = ByteArrayOutputStream()
        val writer = OggOpusWriter(serial = 1) { out.write(it) }
        writer.addPacket(packet(20))
        writer.close()
        val size = out.size()
        writer.close()
        assertEquals(size, out.size())
    }
}
