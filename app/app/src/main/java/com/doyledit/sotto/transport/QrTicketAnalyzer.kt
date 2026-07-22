// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.transport

import androidx.camera.core.ImageAnalysis
import androidx.camera.core.ImageProxy

/**
 * The CameraX analyzer behind the pairing scanner: it looks at each preview frame for
 * the Mac's pairing QR and reports the first ticket it reads
 * (docs/specs/transport.md section 4.1).
 *
 * Delivery is single-shot. [onTicket] starts the pairing handshake, and the camera
 * keeps producing frames of the same code for as long as it is pointed at the Mac, so
 * a second delivery would stack a second `pair.accept` against a single-use offer
 * (transport spec 4.4). Every frame is closed either way; an unclosed [ImageProxy]
 * stalls the analysis pipeline.
 *
 * @property decoder the QR reader applied to each frame's luma plane.
 * @property onTicket called once, on the analyzer's executor, with the scanned ticket.
 */
class QrTicketAnalyzer(
    private val decoder: QrTicketDecoder = QrTicketDecoder(),
    private val onTicket: (String) -> Unit,
) : ImageAnalysis.Analyzer {
    private var delivered = false

    override fun analyze(image: ImageProxy) {
        image.use { frame ->
            if (delivered) return@use
            val plane = frame.planes.firstOrNull() ?: return@use
            val buffer = plane.buffer
            val luminance = ByteArray(buffer.remaining())
            buffer.get(luminance)
            val ticket =
                decoder.decode(
                    luminance = luminance,
                    width = frame.width,
                    height = frame.height,
                    rowStride = plane.rowStride,
                ) ?: return@use
            delivered = true
            onTicket(ticket)
        }
    }
}
