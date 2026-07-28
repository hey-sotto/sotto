// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.sync

import java.io.EOFException
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream

/**
 * Length-prefixed framing for the sync stream (docs/specs/sync.md section 2.1), byte for
 * byte the framing the Mac's `sync.pack_frame` / `read_frame` pin:
 *
 * ```text
 * [4-byte big-endian uint32 length N][N bytes of UTF-8 JSON, no trailing newline]
 * ```
 *
 * One frame is exactly one message. It is deliberately the same shape as the tool-control
 * framing but with its own 8 MiB ceiling, because a sync `batch` legitimately carries a
 * page of message bodies where a control frame carries one tool call. A length past
 * [MAX_SYNC_FRAME] is refused before the buffer is allocated, so a peer cannot drive the
 * app to OOM with a huge length claim.
 */
object SyncFrames {
    /** The maximum sync-frame body length, 8 MiB (docs/specs/sync.md section 2.1). */
    const val MAX_SYNC_FRAME: Int = 8 shl 20

    /**
     * Write one length-prefixed frame. An oversized payload is rejected before anything is
     * written, so a caller never emits a frame the peer is bound to close the stream over.
     *
     * Arguments:
     *     out: The stream to write the frame to.
     *     payload: The UTF-8 JSON body, at most [MAX_SYNC_FRAME] bytes.
     */
    fun writeFrame(
        out: OutputStream,
        payload: ByteArray,
    ) {
        if (payload.size > MAX_SYNC_FRAME) throw IOException(FRAME_TOO_LARGE)
        val len = payload.size
        out.write(
            byteArrayOf(
                (len ushr 24).toByte(),
                (len ushr 16).toByte(),
                (len ushr 8).toByte(),
                len.toByte(),
            ),
        )
        out.write(payload)
        out.flush()
    }

    /**
     * Read one length-prefixed frame.
     *
     * Arguments:
     *     input: The stream to read the frame from.
     *
     * Returns:
     *     The frame body, or null at a clean end of stream (the peer closed between frames).
     */
    fun readFrame(input: InputStream): ByteArray? {
        val prefix = readFully(input, PREFIX_BYTES) ?: return null
        val len =
            ((prefix[0].toInt() and BYTE_MASK) shl 24) or
                ((prefix[1].toInt() and BYTE_MASK) shl 16) or
                ((prefix[2].toInt() and BYTE_MASK) shl 8) or
                (prefix[3].toInt() and BYTE_MASK)
        if (len < 0 || len > MAX_SYNC_FRAME) throw IOException(FRAME_TOO_LARGE)
        return readFully(input, len) ?: throw EOFException("truncated sync frame body")
    }

    /**
     * Read exactly [count] bytes, or null if the stream ends cleanly before any byte is
     * read. A partial read after some bytes have arrived is a truncation, not a clean end.
     */
    private fun readFully(
        input: InputStream,
        count: Int,
    ): ByteArray? {
        val buf = ByteArray(count)
        var read = 0
        while (read < count) {
            val n = input.read(buf, read, count - read)
            if (n < 0) return if (read == 0) null else throw EOFException("truncated sync frame")
            read += n
        }
        return buf
    }

    private const val PREFIX_BYTES = 4
    private const val BYTE_MASK = 0xFF
    private const val FRAME_TOO_LARGE = "sync frame exceeds the 8 MiB maximum"
}
