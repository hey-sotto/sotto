// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.macstt

import androidx.test.ext.junit.runners.AndroidJUnit4
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Test
import org.junit.runner.RunWith
import kotlin.math.PI
import kotlin.math.sin

/**
 * Round-trips a sine through the platform Opus encoder on a real device. The level that owns the
 * phone runs it (`./gradlew connectedDebugAndroidTest`); it is not part of the JVM gate. A device
 * with no platform Opus encoder skips the test, which is exactly the case the PCM16 fallback covers.
 */
@RunWith(AndroidJUnit4::class)
class MediaCodecOpusEncoderInstrumentedTest {
    private fun sine(seconds: Int) =
        ShortArray(16_000 * seconds) { (0.5 * Short.MAX_VALUE * sin(2 * PI * 440 * it / 16_000.0)).toInt().toShort() }

    @Test
    fun aSecondOfSineMakesAboutFiftyTwentyMillisecondPackets() {
        assumeTrue("no platform Opus encoder on this device", MediaCodecOpusEncoder.isAvailable())
        val encoder = MediaCodecOpusEncoder()
        try {
            val packets = encoder.encode(sine(1)) + encoder.finish()
            assertTrue("expected about 50 packets, got ${packets.size}", packets.size in 40..60)
            // 24 kbps VBR is about 60 bytes per 20 ms; allow a wide band.
            val average = packets.sumOf { it.size } / packets.size
            assertTrue("average packet $average bytes", average in 10..200)
            // Every packet is a 20 ms packet (TOC says 960 samples at 48 kHz).
            assertTrue(packets.all { OpusPacket.samplesAt48k(it) == 960 })
            assertTrue("pre-skip ${encoder.preSkip}", encoder.preSkip in 0..2000)
        } finally {
            encoder.release()
        }
    }

    @Test
    fun theSelectorPicksOpusWhenTheEncoderWorksAndTheStreamHasOggPages() {
        assumeTrue("no platform Opus encoder on this device", MediaCodecOpusEncoder.isAvailable())
        val selector = MacUploadEncoderSelector(opus = { MediaCodecOpusEncoder() })
        assertEquals(UploadCodec.OPUS, selector.probe().codec)
        val encoder = selector.create()
        val tone = FloatArray(16_000) { (0.3 * sin(2 * PI * 300 * it / 16_000.0)).toFloat() }
        val bytes = (encoder.encode(tone) + encoder.finish()).fold(ByteArray(0)) { a, b -> a + b }
        encoder.release()
        assertEquals("OggS", String(bytes, 0, 4, Charsets.US_ASCII))
    }
}
