// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools.control

import java.io.EOFException
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream

/**
 * Length-prefixed framing for the control plane (docs/specs/tools.md section 3.1), the
 * exact semantics of `sidecar/src/appctrl.rs` `write_frame`/`read_frame`:
 *
 * ```text
 * [4-byte big-endian uint32 length N][N bytes of UTF-8 JSON]
 * ```
 *
 * One frame is exactly one message. This is NOT newline-delimited: tool arguments and
 * results contain newlines, so a length prefix is required. A frame past [MAX_CTRL_FRAME]
 * is a protocol error, refused before the buffer is allocated so a peer cannot drive the
 * app to OOM with a huge length claim.
 */
object ControlFrames {
    /** The maximum control-frame length, 1 MiB (docs/specs/tools.md section 3.1). */
    const val MAX_CTRL_FRAME: Int = 1 shl 20

    /**
     * Write one length-prefixed frame. A payload past [MAX_CTRL_FRAME] is rejected before
     * anything is written, so a caller cannot emit a frame the peer is bound to reject.
     *
     * Arguments:
     *     out: The stream to write the frame to.
     *     payload: The UTF-8 JSON body, at most [MAX_CTRL_FRAME] bytes.
     */
    fun writeFrame(
        out: OutputStream,
        payload: ByteArray,
    ) {
        if (payload.size > MAX_CTRL_FRAME) {
            throw IOException("control frame exceeds the 1 MiB maximum")
        }
        val len = payload.size
        val prefix =
            byteArrayOf(
                (len ushr 24).toByte(),
                (len ushr 16).toByte(),
                (len ushr 8).toByte(),
                len.toByte(),
            )
        out.write(prefix)
        out.write(payload)
        out.flush()
    }

    /**
     * Read one length-prefixed frame. Returns null on a clean end of stream (the peer
     * closed between frames); a length prefix past [MAX_CTRL_FRAME] is refused before the
     * buffer is allocated rather than trusted.
     *
     * Arguments:
     *     input: The stream to read the frame from.
     *
     * Returns:
     *     The frame body, or null at a clean end of stream.
     */
    fun readFrame(input: InputStream): ByteArray? {
        val prefix = readFully(input, 4) ?: return null
        val len =
            ((prefix[0].toInt() and 0xFF) shl 24) or
                ((prefix[1].toInt() and 0xFF) shl 16) or
                ((prefix[2].toInt() and 0xFF) shl 8) or
                (prefix[3].toInt() and 0xFF)
        if (len < 0 || len > MAX_CTRL_FRAME) {
            throw IOException("control frame exceeds the 1 MiB maximum")
        }
        return readFully(input, len) ?: throw EOFException("truncated control frame body")
    }

    /**
     * Read exactly [count] bytes, or null if the stream ends cleanly before any byte of a
     * prefix is read. A partial read after some bytes have arrived is a truncation and is
     * surfaced by the caller as an error.
     */
    private fun readFully(
        input: InputStream,
        count: Int,
    ): ByteArray? {
        val buf = ByteArray(count)
        var read = 0
        while (read < count) {
            val n = input.read(buf, read, count - read)
            if (n < 0) return if (read == 0) null else throw EOFException("truncated control frame")
            read += n
        }
        return buf
    }
}
