// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.transport

import android.graphics.Rect
import android.media.Image
import androidx.camera.core.ImageInfo
import androidx.camera.core.ImageProxy
import com.google.zxing.BarcodeFormat
import com.google.zxing.EncodeHintType
import com.google.zxing.qrcode.QRCodeWriter
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.nio.ByteBuffer

/**
 * Unit tests for [QrTicketAnalyzer], the CameraX frame analyzer that turns a camera
 * frame into a scanned pairing ticket (docs/specs/transport.md section 4.1).
 *
 * The analyzer is driven with a fake [ImageProxy] carrying a rendered QR code, so the
 * scan path is covered without a camera. Two invariants matter beyond decoding: every
 * frame is closed (an unclosed proxy stalls the CameraX pipeline), and the ticket is
 * delivered exactly once, since the callback starts the pairing handshake.
 */
class QrTicketAnalyzerTest {
    private val ticket = "PMRG433EMVPWSZBCHIRDKNRWGBSDKYZYGQ2TOMJWGM4WIZDEMYZWMNRZGIZDMMTG"

    private class FakeImageProxy(
        private val plane: ByteArray,
        private val frameWidth: Int,
        private val frameHeight: Int,
        private val stride: Int = frameWidth,
    ) : ImageProxy {
        var closed = false
            private set

        private val yPlane =
            object : ImageProxy.PlaneProxy {
                override fun getRowStride(): Int = stride

                override fun getPixelStride(): Int = 1

                override fun getBuffer(): ByteBuffer = ByteBuffer.wrap(plane)
            }

        override fun close() {
            closed = true
        }

        override fun getCropRect(): Rect = Rect()

        override fun setCropRect(rect: Rect?) = Unit

        override fun getFormat(): Int = IMAGE_FORMAT_YUV_420_888

        override fun getWidth(): Int = frameWidth

        override fun getHeight(): Int = frameHeight

        override fun getPlanes(): Array<ImageProxy.PlaneProxy> = arrayOf(yPlane)

        override fun getImageInfo(): ImageInfo = throw UnsupportedOperationException("not read by the analyzer")

        override fun getImage(): Image? = null

        private companion object {
            const val IMAGE_FORMAT_YUV_420_888 = 35
        }
    }

    private fun qrFrame(
        text: String,
        stride: Int = 0,
    ): FakeImageProxy {
        val matrix =
            QRCodeWriter().encode(
                text,
                BarcodeFormat.QR_CODE,
                QR_SIZE,
                QR_SIZE,
                mapOf(EncodeHintType.MARGIN to QUIET_ZONE),
            )
        val rowStride = if (stride > 0) stride else matrix.width
        val plane = ByteArray(rowStride * matrix.height) { WHITE }
        for (y in 0 until matrix.height) {
            for (x in 0 until matrix.width) {
                plane[y * rowStride + x] = if (matrix.get(x, y)) BLACK else WHITE
            }
        }
        return FakeImageProxy(plane, matrix.width, matrix.height, rowStride)
    }

    private fun blankFrame(): FakeImageProxy = FakeImageProxy(ByteArray(QR_SIZE * QR_SIZE) { WHITE }, QR_SIZE, QR_SIZE)

    @Test
    fun deliversTheTicketScannedFromAFrame() {
        val scanned = mutableListOf<String>()
        val analyzer = QrTicketAnalyzer(onTicket = { scanned.add(it) })

        analyzer.analyze(qrFrame(ticket))

        assertEquals(listOf(ticket), scanned)
    }

    @Test
    fun honorsTheCameraRowStride() {
        val scanned = mutableListOf<String>()
        val analyzer = QrTicketAnalyzer(onTicket = { scanned.add(it) })

        analyzer.analyze(qrFrame(ticket, stride = QR_SIZE + STRIDE_PADDING))

        assertEquals(listOf(ticket), scanned)
    }

    @Test
    fun deliversOnlyTheFirstScan() {
        val scanned = mutableListOf<String>()
        val analyzer = QrTicketAnalyzer(onTicket = { scanned.add(it) })

        analyzer.analyze(qrFrame(ticket))
        analyzer.analyze(qrFrame(ticket))

        assertEquals(listOf(ticket), scanned)
    }

    @Test
    fun ignoresAFrameWithNoCode() {
        val scanned = mutableListOf<String>()
        val analyzer = QrTicketAnalyzer(onTicket = { scanned.add(it) })

        analyzer.analyze(blankFrame())

        assertTrue(scanned.isEmpty())
    }

    @Test
    fun closesEveryFrameItIsHanded() {
        val analyzer = QrTicketAnalyzer(onTicket = {})
        val hit = qrFrame(ticket)
        val miss = blankFrame()
        val afterHit = qrFrame(ticket)

        analyzer.analyze(hit)
        analyzer.analyze(miss)
        analyzer.analyze(afterHit)

        assertTrue(hit.closed)
        assertTrue(miss.closed)
        assertTrue(afterHit.closed)
    }

    private companion object {
        const val BLACK: Byte = 0
        const val WHITE: Byte = -1 // 0xFF as a signed byte
        const val QR_SIZE = 512
        const val QUIET_ZONE = 4
        const val STRIDE_PADDING = 24
    }
}
