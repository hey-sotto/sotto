// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.macstt

import java.nio.ByteBuffer
import java.nio.ByteOrder

/**
 * Builds a valid Ogg Opus stream (RFC 7845) from raw Opus packets. Android has no Ogg muxer that
 * writes to a stream (`MediaMuxer` needs a file), so the uplink body of `docs/specs/audio.md`
 * section 12 is framed here. Everything stays in memory: each finished page goes to [sink] and is
 * not kept.
 *
 * The first two pages (`OpusHead`, `OpusTags`) go out as the first packet arrives, or on [close]
 * for an empty stream. Audio pages hold [packetsPerPage] whole packets (five 20 ms packets is about
 * 100 ms) and are flushed as the last packet of the page arrives. [close] flushes the remainder
 * with the end-of-stream flag, or writes an empty end-of-stream page when nothing is pending.
 * Granule positions count 48 kHz samples as the Opus spec says, read from each packet's TOC byte.
 *
 * Not thread safe: one writer is driven from one thread.
 *
 * Arguments:
 *     serial: The Ogg stream serial number.
 *     preSkip: The `OpusHead` pre-skip, in 48 kHz samples.
 *     inputSampleRate: The `OpusHead` input sample rate (16000 on the uplink).
 *     packetsPerPage: How many packets a page holds before it is flushed.
 *     sink: Receives each finished page.
 */
class OggOpusWriter(
    private val serial: Int,
    private val preSkip: Int = DEFAULT_PRE_SKIP,
    private val inputSampleRate: Int = UPLINK_SAMPLE_RATE,
    private val packetsPerPage: Int = DEFAULT_PACKETS_PER_PAGE,
    private val sink: (ByteArray) -> Unit,
) {
    private val pending = ArrayList<ByteArray>()
    private var granule = 0L
    private var sequence = 0
    private var headersWritten = false
    private var closed = false

    init {
        require(packetsPerPage in 1..MAX_PACKETS_PER_PAGE) { "packetsPerPage out of range" }
    }

    /**
     * Add one Opus packet. A full page is flushed before this returns.
     *
     * Arguments:
     *     packet: The raw Opus packet (TOC byte first).
     */
    fun addPacket(packet: ByteArray) {
        check(!closed) { "the stream is closed" }
        require(packet.isNotEmpty()) { "an Opus packet has at least a TOC byte" }
        writeHeaders()
        pending += packet
        granule += OpusPacket.samplesAt48k(packet)
        if (pending.size >= packetsPerPage) flush(endOfStream = false)
    }

    /** Flush what is pending as the end-of-stream page. Safe to call more than once. */
    fun close() {
        if (closed) return
        writeHeaders()
        flush(endOfStream = true)
        closed = true
    }

    private fun writeHeaders() {
        if (headersWritten) return
        headersWritten = true
        val head =
            ByteBuffer.allocate(OPUS_HEAD_SIZE).order(ByteOrder.LITTLE_ENDIAN)
                .put(OPUS_HEAD_MAGIC).put(VERSION).put(CHANNELS)
                .putShort(preSkip.toShort()).putInt(inputSampleRate).putShort(0).put(MAPPING_FAMILY_0)
                .array()
        emit(listOf(head), flags = FLAG_BOS, granulePosition = 0)
        val vendor = VENDOR.toByteArray(Charsets.US_ASCII)
        val tags =
            ByteBuffer.allocate(OPUS_TAGS_MAGIC.size + 4 + vendor.size + 4).order(ByteOrder.LITTLE_ENDIAN)
                .put(OPUS_TAGS_MAGIC).putInt(vendor.size).put(vendor).putInt(0)
                .array()
        emit(listOf(tags), flags = 0, granulePosition = 0)
    }

    private fun flush(endOfStream: Boolean) {
        if (pending.isEmpty() && !endOfStream) return
        emit(pending.toList(), flags = if (endOfStream) FLAG_EOS else 0, granulePosition = granule)
        pending.clear()
    }

    private fun emit(
        packets: List<ByteArray>,
        flags: Int,
        granulePosition: Long,
    ) {
        val lacing = ArrayList<Int>()
        for (packet in packets) {
            var left = packet.size
            while (left >= MAX_SEGMENT) {
                lacing += MAX_SEGMENT
                left -= MAX_SEGMENT
            }
            lacing += left
        }
        require(lacing.size <= MAX_SEGMENTS) { "a packet is too large for one Ogg page" }
        val payload = packets.sumOf { it.size }
        val page = ByteBuffer.allocate(HEADER_SIZE + lacing.size + payload).order(ByteOrder.LITTLE_ENDIAN)
        page.put(CAPTURE_PATTERN).put(0).put(flags.toByte())
        page.putLong(granulePosition).putInt(serial).putInt(sequence++).putInt(0).put(lacing.size.toByte())
        lacing.forEach { page.put(it.toByte()) }
        packets.forEach { page.put(it) }
        val bytes = page.array()
        val crc = OggCrc.of(bytes)
        ByteBuffer.wrap(bytes).order(ByteOrder.LITTLE_ENDIAN).putInt(CRC_OFFSET, crc)
        sink(bytes)
    }

    companion object {
        /** libopus's pre-skip at 48 kHz for the default encoder lookahead. */
        const val DEFAULT_PRE_SKIP = 312

        /** The microphone and encoder input rate. */
        const val UPLINK_SAMPLE_RATE = 16_000

        /** Five 20 ms packets make a page of about 100 ms. */
        const val DEFAULT_PACKETS_PER_PAGE = 5

        private const val MAX_PACKETS_PER_PAGE = 50
        private const val VENDOR = "sotto"
        private const val VERSION: Byte = 1
        private const val CHANNELS: Byte = 1
        private const val MAPPING_FAMILY_0: Byte = 0
        private const val OPUS_HEAD_SIZE = 19
        private const val HEADER_SIZE = 27
        private const val CRC_OFFSET = 22
        private const val MAX_SEGMENT = 255
        private const val MAX_SEGMENTS = 255
        private const val FLAG_BOS = 0x02
        private const val FLAG_EOS = 0x04
        private val CAPTURE_PATTERN = "OggS".toByteArray(Charsets.US_ASCII)
        private val OPUS_HEAD_MAGIC = "OpusHead".toByteArray(Charsets.US_ASCII)
        private val OPUS_TAGS_MAGIC = "OpusTags".toByteArray(Charsets.US_ASCII)
    }
}

/** The Ogg page checksum: CRC-32 with polynomial 0x04C11DB7, initial value 0, no reflection, no final xor. */
internal object OggCrc {
    private const val POLYNOMIAL = 0x04C11DB7
    private const val TABLE_SIZE = 256
    private const val BITS = 8
    private const val TOP_SHIFT = 24
    private const val BYTE_MASK = 0xFF
    private val table =
        IntArray(TABLE_SIZE) { index ->
            var crc = index shl TOP_SHIFT
            repeat(BITS) { crc = if (crc < 0) (crc shl 1) xor POLYNOMIAL else crc shl 1 }
            crc
        }

    /** The checksum of [data], which must have its CRC field zeroed. */
    fun of(data: ByteArray): Int {
        var crc = 0
        for (byte in data) {
            crc = (crc shl BITS) xor table[((crc ushr TOP_SHIFT) xor (byte.toInt() and BYTE_MASK)) and BYTE_MASK]
        }
        return crc
    }
}

/** What the writer needs to know about an Opus packet: how long it is (RFC 6716 section 3.1). */
internal object OpusPacket {
    private const val SAMPLES_PER_MS = 48
    private const val TOC_CONFIG_SHIFT = 3
    private const val SILK_CONFIGS = 12
    private const val HYBRID_CONFIGS = 16
    private const val FRAME_COUNT_MASK = 0x3F
    private const val CODE_MASK = 0x03
    private const val CODE_ARBITRARY = 3
    private const val TENTHS_PER_MS = 10
    private val SILK_FRAME_TENTHS = intArrayOf(100, 200, 400, 600)
    private val HYBRID_FRAME_TENTHS = intArrayOf(100, 200)
    private val CELT_FRAME_TENTHS = intArrayOf(25, 50, 100, 200)

    /** The number of 48 kHz samples [packet] decodes to. */
    fun samplesAt48k(packet: ByteArray): Int {
        val toc = packet[0].toInt() and 0xFF
        val config = toc shr TOC_CONFIG_SHIFT
        val tenths =
            when {
                config < SILK_CONFIGS -> SILK_FRAME_TENTHS[config % SILK_FRAME_TENTHS.size]
                config < HYBRID_CONFIGS -> HYBRID_FRAME_TENTHS[config % HYBRID_FRAME_TENTHS.size]
                else -> CELT_FRAME_TENTHS[config % CELT_FRAME_TENTHS.size]
            }
        val frames =
            when (toc and CODE_MASK) {
                0 -> 1
                CODE_ARBITRARY -> if (packet.size > 1) packet[1].toInt() and FRAME_COUNT_MASK else 1
                else -> 2
            }
        return frames * tenths * SAMPLES_PER_MS / TENTHS_PER_MS
    }
}
