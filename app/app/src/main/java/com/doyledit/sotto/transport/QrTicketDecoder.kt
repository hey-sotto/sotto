// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.transport

import com.google.zxing.BarcodeFormat
import com.google.zxing.BinaryBitmap
import com.google.zxing.DecodeHintType
import com.google.zxing.MultiFormatReader
import com.google.zxing.NotFoundException
import com.google.zxing.PlanarYUVLuminanceSource
import com.google.zxing.common.HybridBinarizer

/**
 * Reads a pairing ticket out of a camera frame (docs/specs/transport.md section 4.1:
 * the Mac shows the ticket as a QR code and the phone scans it, so no one retypes a
 * 64-hex NodeId).
 *
 * The decoder takes the raw 8-bit luminance plane a camera hands back, which is
 * exactly what ZXing wants, so a frame is decoded without allocating a Bitmap. The
 * implementation is pure JVM (no Play Services, which the GrapheneOS target may not
 * have), so the scan path is unit-testable off-device.
 *
 * Instances are not thread-safe: the reader is reused across frames, and CameraX
 * delivers frames to one analyzer executor.
 */
class QrTicketDecoder {
    private val reader =
        MultiFormatReader().apply {
            setHints(
                mapOf(
                    DecodeHintType.POSSIBLE_FORMATS to listOf(BarcodeFormat.QR_CODE),
                    // A ticket QR is dense (a base32 payload), and the frame may be held at
                    // an angle, so spend the extra pass rather than make the user re-aim.
                    DecodeHintType.TRY_HARDER to true,
                ),
            )
        }

    /**
     * Decode the QR code in one luminance frame.
     *
     * @param luminance the frame's 8-bit luma plane, row-major.
     * @param width the frame width in pixels.
     * @param height the frame height in pixels.
     * @param rowStride bytes per row, which a camera may pad beyond [width].
     * @return the decoded text, or null when the frame holds no readable code.
     */
    fun decode(
        luminance: ByteArray,
        width: Int,
        height: Int,
        rowStride: Int = width,
    ): String? {
        // A malformed frame (zero-sized, or a buffer shorter than its declared geometry) is
        // dropped rather than thrown: the scanner keeps looking at the next frame.
        val malformed = width <= 0 || height <= 0 || rowStride < width || luminance.size < rowStride * height
        if (malformed) return null
        val source =
            PlanarYUVLuminanceSource(
                luminance,
                rowStride,
                height,
                0,
                0,
                width,
                height,
                false,
            )
        return try {
            reader.decodeWithState(BinaryBitmap(HybridBinarizer(source))).text
        } catch (_: NotFoundException) {
            // The overwhelmingly common case: a frame the user has not aimed yet.
            null
        } finally {
            reader.reset()
        }
    }
}
