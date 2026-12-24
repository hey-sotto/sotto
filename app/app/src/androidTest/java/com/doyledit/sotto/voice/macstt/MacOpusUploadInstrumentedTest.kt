// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.macstt

import androidx.test.ext.junit.runners.AndroidJUnit4
import com.doyledit.sotto.voice.READ_CHUNK
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Test
import org.junit.runner.RunWith
import java.io.ByteArrayOutputStream
import kotlin.math.PI
import kotlin.math.abs
import kotlin.math.sin

/**
 * The production Opus path on a real device: the selector with the platform encoder (no fake),
 * capture-shaped buffers, and the Ogg framing the Mac decodes. The level that owns the phone runs it.
 * A device with no platform Opus encoder skips.
 */
@RunWith(AndroidJUnit4::class)
class MacOpusUploadInstrumentedTest {
    private class Page(val flags: Int, val granule: Long, val packets: List<ByteArray>)

    private fun pages(stream: ByteArray): List<Page> {
        val out = mutableListOf<Page>()
        var pos = 0
        while (pos < stream.size) {
            assertEquals("OggS", String(stream, pos, 4, Charsets.US_ASCII))
            var granule = 0L
            for (i in 7 downTo 0) granule = (granule shl 8) or (stream[pos + 6 + i].toLong() and 0xFF)
            val segments = stream[pos + 26].toInt() and 0xFF
            var at = pos + 27 + segments
            val packets = mutableListOf<ByteArray>()
            var current = ByteArrayOutputStream()
            for (s in 0 until segments) {
                val size = stream[pos + 27 + s].toInt() and 0xFF
                current.write(stream, at, size)
                at += size
                if (size < 255) {
                    packets += current.toByteArray()
                    current = ByteArrayOutputStream()
                }
            }
            out += Page(stream[pos + 5].toInt(), granule, packets)
            pos = at
        }
        return out
    }

    /** About 3.5 s in READ_CHUNK buffers: tone, a silent second, tone. */
    private fun captureFrames(): List<FloatArray> {
        val total = 16_000 * 7 / 2
        val all =
            FloatArray(total) {
                val silent = it in 16_000 until 32_000
                if (silent) 0f else (0.3 * sin(2 * PI * 300 * it / 16_000.0)).toFloat()
            }
        return all.toList().chunked(READ_CHUNK).map { it.toFloatArray() }
    }

    private fun selector() = MacUploadEncoderSelector(opus = { MediaCodecOpusEncoder() })

    private fun assumeOpus() = assumeTrue("no platform Opus encoder on this device", MediaCodecOpusEncoder.isAvailable())

    @Test
    fun theProductionSelectorBuildsAStreamTheMacCanDecode() {
        assumeOpus()
        val selector = selector()
        val probed = selector.probe()
        assertEquals(UploadCodec.OPUS, probed.codec)
        assertEquals(EncoderReason.OK, probed.reason)
        val frames = captureFrames()
        val encoder = selector.create()
        val bytes = ByteArrayOutputStream()
        try {
            frames.forEach { frame -> encoder.encode(frame).forEach { bytes.write(it) } }
            encoder.finish().forEach { bytes.write(it) }
        } finally {
            encoder.release()
        }
        val stream = bytes.toByteArray()
        assertEquals("OggS", String(stream, 0, 4, Charsets.US_ASCII))
        val all = pages(stream)
        val head = all[0].packets.single()
        assertEquals("OpusHead", String(head, 0, 8, Charsets.US_ASCII))
        assertEquals(1, head[8].toInt())
        assertEquals(1, head[9].toInt())
        val preSkip = (head[10].toInt() and 0xFF) or ((head[11].toInt() and 0xFF) shl 8)
        assertTrue("pre-skip $preSkip", preSkip in 0..2000)
        assertEquals(16_000, (0 until 4).sumOf { (head[12 + it].toInt() and 0xFF) shl (8 * it) })
        assertEquals("OpusTags", String(all[1].packets.single(), 0, 8, Charsets.US_ASCII))
        val audio = all.drop(2)
        assertTrue(audio.zipWithNext().all { (a, b) -> b.granule >= a.granule })
        assertTrue("last page must end the stream", all.last().flags and 0x04 != 0)
        val packets = audio.flatMap { it.packets }
        assertTrue(packets.all { OpusPacket.samplesAt48k(it) == 960 })
        val audioSamples48k = frames.sumOf { it.size } * 3L
        val granule = audio.last().granule - preSkip
        val packetLength = 960
        assertTrue("granule $granule vs $audioSamples48k", abs(granule - audioSamples48k) <= packetLength)
    }

    @Test
    fun anEncoderThatFailsTheSelfTestMakesTheSelectorUsePcm16() {
        val failing =
            object : OpusPacketEncoder {
                override val preSkip = 312

                override fun encode(pcm: ShortArray): List<ByteArray> = error("fault")

                override fun finish(): List<ByteArray> = emptyList()

                override fun release() = Unit
            }
        val selector = MacUploadEncoderSelector(opus = { failing })
        assertEquals(EncoderReason.SELF_TEST_FAILED, selector.probe().reason)
        assertEquals(UploadCodec.PCM16, selector.create().choice.codec)
    }

    @Test
    fun theRealEncoderIsChosenAgainAndFallsBackOnlyAfterTheReport() {
        assumeOpus()
        val working = selector()
        working.probe()
        assertEquals(UploadCodec.OPUS, working.create().choice.codec)
        working.reportEncoderFailure()
        assertEquals(EncoderReason.ENCODER_FAILED, working.create().choice.reason)
    }

    @Test
    fun theCaptureWorkerHandsTheTransportAnOggBodyThatEndsTheStream() {
        assumeOpus()
        val selector = selector()
        selector.probe()
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
        val transport = RecordingTransport()
        val transcriber =
            UploadingMacTranscriber(
                policy = MacTranscriptionPolicy { true },
                link = MacLinkStatus(LinkHealthProbe { null }) { System.nanoTime() / 1_000_000 },
                uploader = MacAudioUploader(transport, scope, { System.nanoTime() / 1_000_000 }),
                newEncoder = selector::create,
                scope = scope,
                clock = { System.nanoTime() / 1_000_000 },
                onEncoderFailure = selector::reportEncoderFailure,
            )
        try {
            val report =
                runBlocking {
                    val capture = transcriber.begin(UploadCaptureKind.DICTATION)
                    captureFrames().forEach { capture.offer(it) }
                    capture.endOfSpeech()
                    capture.await()
                }
            assertNotNull(report)
            assertEquals(MacSttOutcome.OK, report!!.outcome)
            assertEquals("audio/ogg; codecs=opus", transport.contentType)
            val body = transport.body.toByteArray()
            assertEquals("OggS", String(body, 0, 4, Charsets.US_ASCII))
            assertTrue(pages(body).last().flags and 0x04 != 0)
        } finally {
            scope.cancel()
        }
    }

    private class RecordingTransport : UploadTransport {
        override val lastSetupMillis: Long? = 1
        var contentType: String? = null
        val body = ByteArrayOutputStream()

        override suspend fun open(contentType: String): UploadStream {
            this.contentType = contentType
            return object : UploadStream {
                override suspend fun write(chunk: ByteArray) = body.write(chunk)

                override suspend fun finish() = UploadReply(200, """{"text":"ok","duration":3.5}""")

                override fun abort() = Unit
            }
        }
    }
}
