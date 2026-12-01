// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.transport

import com.google.zxing.BarcodeFormat
import com.google.zxing.EncodeHintType
import com.google.zxing.common.BitMatrix
import com.google.zxing.qrcode.QRCodeWriter
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/**
 * Unit tests for [QrTicketDecoder], the pairing QR reader (docs/specs/transport.md
 * section 4.1: the phone scans the Mac's ticket rather than the user retyping a
 * 64-hex NodeId).
 *
 * The fixtures are real QR codes: each test encodes a ticket with ZXing's writer,
 * renders the matrix into the same 8-bit luminance plane CameraX hands an analyzer,
 * and asserts the decoder reads the ticket back. That covers the decode path end to
 * end on the JVM, with no camera and no device.
 */
class QrTicketDecoderTest {
    private val decoder = QrTicketDecoder()

    // A real base32 pairing ticket (the same fixture PairingTicketTest decodes, for a Mac at 192.168.50.10:60900).
    private val ticket =
        "PMRG433EMVPWSZBCHIRDKNRWGBSDKYZYGQ2TOMJWGM4WIZDEMYZWMNRZGIZDMMTGGE4DGZRQHA2DEYLC" +
            "GBRTGNTGGI2DMYTGGFSGKYLFMNSWGN3EHBRGMN3EMURCYITSMVWGC6K7OVZGYIR2EJUHI5DQOM5C6L3S" +
            "MVWGC6JOMV4GC3LQNRSS6IRMEJSGS4TFMN2F6YLEMRZGK43TMVZSEOS3EIYTSMROGE3DQLRVGAXDCMB2" +
            "GYYDSMBQEJOSYITON5XGGZJCHIRDAMBRGEZDEMZTGQ2DKNJWGY3TOIRMEJSXQ4DJOJSXGX3BOQRDUOJZ" +
            "HE4TSOJZHE4TS7I"

    /** Render a QR matrix into a row-major luminance plane, optionally padding each row. */
    private fun luminance(
        matrix: BitMatrix,
        rowStride: Int = matrix.width,
    ): ByteArray {
        val plane = ByteArray(rowStride * matrix.height) { WHITE }
        for (y in 0 until matrix.height) {
            for (x in 0 until matrix.width) {
                plane[y * rowStride + x] = if (matrix.get(x, y)) BLACK else WHITE
            }
        }
        return plane
    }

    private fun encode(
        text: String,
        size: Int = QR_SIZE,
    ): BitMatrix =
        QRCodeWriter().encode(
            text,
            BarcodeFormat.QR_CODE,
            size,
            size,
            mapOf(EncodeHintType.MARGIN to QUIET_ZONE),
        )

    @Test
    fun readsAPairingTicketOutOfAQrFrame() {
        val matrix = encode(ticket)

        val decoded = decoder.decode(luminance(matrix), matrix.width, matrix.height)

        assertEquals(ticket, decoded)
    }

    @Test
    fun readsAFrameWhoseRowsArePaddedToTheCameraStride() {
        // CameraX hands back a Y plane whose rowStride can exceed the image width; the
        // decoder must honor the stride instead of assuming a packed buffer.
        val matrix = encode(ticket)
        val rowStride = matrix.width + STRIDE_PADDING

        val decoded = decoder.decode(luminance(matrix, rowStride), matrix.width, matrix.height, rowStride)

        assertEquals(ticket, decoded)
    }

    @Test
    fun returnsNullForAFrameWithNoCode() {
        val blank = ByteArray(QR_SIZE * QR_SIZE) { WHITE }

        assertNull(decoder.decode(blank, QR_SIZE, QR_SIZE))
    }

    @Test
    fun returnsNullForAFrameSmallerThanItsDeclaredSize() {
        // A truncated buffer is a malformed frame, not a crash: the scanner drops it and
        // keeps looking at the next one.
        assertNull(decoder.decode(ByteArray(QR_SIZE), QR_SIZE, QR_SIZE))
    }

    @Test
    fun readsATicketThatFillsOnlyPartOfTheFrame() {
        // The user rarely centers the QR perfectly; a code in the corner of a larger frame
        // must still decode.
        val matrix = encode(ticket, size = QR_SIZE)
        val frameWidth = QR_SIZE * 2
        val frame = ByteArray(frameWidth * frameWidth) { WHITE }
        for (y in 0 until matrix.height) {
            for (x in 0 until matrix.width) {
                frame[y * frameWidth + x] = if (matrix.get(x, y)) BLACK else WHITE
            }
        }

        assertEquals(ticket, decoder.decode(frame, frameWidth, frameWidth))
    }

    private companion object {
        const val BLACK: Byte = 0
        const val WHITE: Byte = -1 // 0xFF as a signed byte
        const val QR_SIZE = 512
        const val QUIET_ZONE = 4
        const val STRIDE_PADDING = 24
    }
}
