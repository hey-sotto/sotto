// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.macstt

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.math.PI
import kotlin.math.sin

/** An Opus packet encoder that turns every 320 samples into one 20 ms packet. */
private class FakeOpusPacketEncoder(
    override val preSkip: Int = 312,
    private val failOnEncode: Boolean = false,
) : OpusPacketEncoder {
    var released = false
    private var carried = 0
    private var finished = false

    override fun encode(pcm: ShortArray): List<ByteArray> {
        check(!failOnEncode) { "encoder fault" }
        carried += pcm.size
        val out = ArrayList<ByteArray>()
        while (carried >= FRAME) {
            carried -= FRAME
            out += ByteArray(40) { 0x22 }.also { it[0] = 0xF8.toByte() }
        }
        return out
    }

    override fun finish(): List<ByteArray> {
        finished = true
        return emptyList()
    }

    override fun release() {
        released = true
    }

    companion object {
        const val FRAME = 320
    }
}

private fun sine(samples: Int) = FloatArray(samples) { (0.5 * sin(2 * PI * 440 * it / 16000.0)).toFloat() }

class Pcm16EncoderTest {
    @Test
    fun theContentTypeIsTheDocumentedL16Type() {
        assertEquals("audio/L16; rate=16000; channels=1", Pcm16Encoder().contentType)
    }

    @Test
    fun samplesBecomeBigEndianPcm16() {
        val out = Pcm16Encoder().encode(floatArrayOf(0.5f, -1.0f, 1.0f, 0f, 2.0f))
        assertEquals(1, out.size)
        // 0.5 -> 0x4000, -1.0 -> 0x8000, 1.0 clamps to 0x7FFF, 0 -> 0x0000, 2.0 clamps to 0x7FFF.
        val expected =
            byteArrayOf(0x40, 0x00, 0x80.toByte(), 0x00, 0x7F, 0xFF.toByte(), 0x00, 0x00, 0x7F, 0xFF.toByte())
        assertArrayEquals(expected, out[0])
    }

    @Test
    fun finishHasNothingLeftToSend() {
        assertEquals(emptyList<ByteArray>(), Pcm16Encoder().finish())
    }

    @Test
    fun anEmptyFrameYieldsNoChunk() {
        assertEquals(emptyList<ByteArray>(), Pcm16Encoder().encode(FloatArray(0)))
    }
}

class OggOpusUploadEncoderTest {
    @Test
    fun theContentTypeIsOggOpus() {
        assertEquals("audio/ogg; codecs=opus", OggOpusUploadEncoder(FakeOpusPacketEncoder(), serial = 1).contentType)
    }

    @Test
    fun theHeaderPagesAndFirstAudioPageComeOutAsFivePacketsArrive() {
        val encoder = OggOpusUploadEncoder(FakeOpusPacketEncoder(), serial = 1)
        val out = encoder.encode(sine(320 * 5))
        val joined = out.fold(ByteArray(0)) { a, b -> a + b }
        assertEquals("OggS", String(joined, 0, 4))
        assertTrue(String(joined, Charsets.ISO_8859_1).contains("OpusHead"))
        assertTrue(String(joined, Charsets.ISO_8859_1).contains("OpusTags"))
        assertEquals(5, encoder.packetsEmitted)
    }

    @Test
    fun nothingIsHeldBackBetweenFrames() {
        val encoder = OggOpusUploadEncoder(FakeOpusPacketEncoder(), serial = 1)
        assertTrue(encoder.encode(sine(100)).isEmpty())
        assertFalse(encoder.encode(sine(1600)).isEmpty())
    }

    @Test
    fun finishEmitsTheEndOfStreamPage() {
        val encoder = OggOpusUploadEncoder(FakeOpusPacketEncoder(), serial = 1)
        encoder.encode(sine(320 * 7))
        val last = encoder.finish().last()
        assertEquals("OggS", String(last, 0, 4))
        assertEquals(0x04, last[5].toInt())
    }

    @Test
    fun releaseReleasesThePacketEncoder() {
        val fake = FakeOpusPacketEncoder()
        OggOpusUploadEncoder(fake, serial = 1).release()
        assertTrue(fake.released)
    }

    @Test
    fun thePreSkipComesFromThePacketEncoder() {
        val out = OggOpusUploadEncoder(FakeOpusPacketEncoder(preSkip = 400), serial = 1).encode(sine(320 * 5))[0]
        // OpusHead payload starts at 28; pre-skip is at payload offset 10 (little endian).
        val head = out.copyOfRange(28, 28 + 19)
        assertEquals(400, (head[10].toInt() and 0xFF) or ((head[11].toInt() and 0xFF) shl 8))
    }
}

class MacUploadEncoderSelectorTest {
    private fun selector(
        opus: (() -> OpusPacketEncoder)?,
        preferPcm16: Boolean = false,
    ) = MacUploadEncoderSelector(opus = opus, preferPcm16 = { preferPcm16 }, serial = { 1 })

    @Test
    fun anOpusEncoderThatPassesTheSelfTestIsChosen() {
        val choice = selector({ FakeOpusPacketEncoder() }).probe()
        assertEquals(UploadCodec.OPUS, choice.codec)
        assertEquals(EncoderReason.OK, choice.reason)
    }

    @Test
    fun theSettingForcesPcm16WithoutProbingOpus() {
        var created = 0
        val choice =
            selector({
                created++
                FakeOpusPacketEncoder()
            }, preferPcm16 = true).probe()
        assertEquals(UploadCodec.PCM16, choice.codec)
        assertEquals(EncoderReason.SETTING, choice.reason)
        assertEquals(0, created)
    }

    @Test
    fun noPlatformEncoderFallsBackToPcm16() {
        val choice = selector(null).probe()
        assertEquals(UploadCodec.PCM16, choice.codec)
        assertEquals(EncoderReason.NO_ENCODER, choice.reason)
    }

    @Test
    fun anEncoderThatThrowsFallsBackToPcm16() {
        val choice = selector({ FakeOpusPacketEncoder(failOnEncode = true) }).probe()
        assertEquals(UploadCodec.PCM16, choice.codec)
        assertEquals(EncoderReason.SELF_TEST_FAILED, choice.reason)
    }

    @Test
    fun anEncoderThatEmitsTooFewPacketsFallsBackToPcm16() {
        val silent =
            object : OpusPacketEncoder by FakeOpusPacketEncoder() {
                override fun encode(pcm: ShortArray) = emptyList<ByteArray>()
            }
        val choice = selector({ silent }).probe()
        assertEquals(UploadCodec.PCM16, choice.codec)
        assertEquals(EncoderReason.SELF_TEST_FAILED, choice.reason)
    }

    @Test
    fun theSelfTestEncoderIsReleasedAndTheProbeRunsOnce() {
        val made = mutableListOf<FakeOpusPacketEncoder>()
        val sel = selector({ FakeOpusPacketEncoder().also { made += it } })
        sel.probe()
        sel.probe()
        assertEquals(1, made.size)
        assertTrue(made[0].released)
    }

    @Test
    fun createBuildsTheChosenEncoder() {
        val sel = selector({ FakeOpusPacketEncoder() }).also { it.probe() }
        assertEquals("audio/ogg; codecs=opus", sel.create().contentType)
        assertEquals(EncoderChoice(UploadCodec.OPUS, EncoderReason.OK).reason, sel.create().choice.reason)
        assertEquals("audio/L16; rate=16000; channels=1", selector(null).create().contentType)
    }

    @Test
    fun theSettingIsReadEachTimeSoAToggleTakesEffectOnTheNextCapture() {
        var pcm = false
        val sel = MacUploadEncoderSelector(opus = { FakeOpusPacketEncoder() }, preferPcm16 = { pcm }, serial = { 1 })
        assertEquals(UploadCodec.OPUS, sel.probe().codec)
        pcm = true
        assertEquals(UploadCodec.PCM16, sel.probe().codec)
    }

    @Test
    fun createBeforeTheProbeUsesPcm16WithoutRunningTheSelfTest() {
        var created = 0
        val sel =
            selector({
                created++
                FakeOpusPacketEncoder()
            })
        val encoder = sel.create()
        assertEquals(UploadCodec.PCM16, encoder.choice.codec)
        assertEquals(EncoderReason.PROBING, encoder.choice.reason)
        assertEquals(0, created)
    }

    @Test
    fun createNeverWaitsForAProbeThatIsStillRunning() {
        val inside = java.util.concurrent.CountDownLatch(1)
        val release = java.util.concurrent.CountDownLatch(1)
        val sel =
            selector({
                inside.countDown()
                release.await(5, java.util.concurrent.TimeUnit.SECONDS)
                FakeOpusPacketEncoder()
            })
        val prober = Thread { sel.probe() }.also { it.start() }
        try {
            assertTrue(inside.await(5, java.util.concurrent.TimeUnit.SECONDS))
            assertEquals(EncoderReason.PROBING, sel.create().choice.reason)
        } finally {
            release.countDown()
            prober.join(5_000)
        }
        assertEquals(UploadCodec.OPUS, sel.create().choice.codec)
    }

    @Test
    fun anEncoderFailureMakesEveryLaterCaptureUsePcm16() {
        val sel = selector({ FakeOpusPacketEncoder() }).also { it.probe() }
        sel.reportEncoderFailure()
        val encoder = sel.create()
        assertEquals(UploadCodec.PCM16, encoder.choice.codec)
        assertEquals(EncoderReason.ENCODER_FAILED, encoder.choice.reason)
        assertEquals(EncoderReason.ENCODER_FAILED, sel.probe().reason)
    }

    @Test
    fun theSettingStillOutranksAReportedFailure() {
        val sel = MacUploadEncoderSelector(opus = { FakeOpusPacketEncoder() }, preferPcm16 = { true }, serial = { 1 })
        sel.reportEncoderFailure()
        assertEquals(EncoderReason.SETTING, sel.create().choice.reason)
    }
}
