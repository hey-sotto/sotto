// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.macstt

import kotlin.math.PI
import kotlin.math.roundToInt
import kotlin.math.sin

/**
 * Turns the microphone's 16 kHz mono float frames into the bytes of the Mac upload body
 * (`docs/specs/audio.md` section 12). Everything is in memory: nothing here writes a file.
 * One encoder serves one capture and is driven from one thread.
 */
interface MacUploadEncoder {
    /** The `Content-Type` of the body this encoder produces. */
    val contentType: String

    /**
     * Encode one frame.
     *
     * Arguments:
     *     samples: 16 kHz mono samples in -1..1, any length.
     *
     * Returns:
     *     The body bytes ready to send now. Empty while the encoder is still buffering.
     */
    fun encode(samples: FloatArray): List<ByteArray>

    /** Flush what the encoder still holds and end the stream. Returns the final body bytes. */
    fun finish(): List<ByteArray>

    /** Free the encoder. Safe to call more than once. */
    fun release()
}

/** Which wire format the phone uploads. */
enum class UploadCodec(val label: String) {
    /** Ogg Opus, the format of record. */
    OPUS("opus"),

    /** 16 kHz mono PCM16 (`audio/L16`), the documented fallback. */
    PCM16("pcm16"),
}

/**
 * The probe's answer, for the outcome log.
 *
 * Arguments:
 *     codec: The format the phone will upload.
 *     reason: A fixed word: `ok`, `setting`, `no_encoder` or `self_test_failed`. Never free text.
 */
class EncoderChoice(val codec: UploadCodec, val reason: String)

/**
 * The documented fallback: `audio/L16; rate=16000; channels=1` (RFC 3551), big-endian samples, so
 * the phone byte-swaps what it captured. Section 12.8 of the audio contract.
 */
class Pcm16Encoder : MacUploadEncoder {
    override val contentType: String = CONTENT_TYPE

    override fun encode(samples: FloatArray): List<ByteArray> {
        if (samples.isEmpty()) return emptyList()
        val out = ByteArray(samples.size * 2)
        samples.forEachIndexed { index, sample ->
            val value = toPcm16(sample)
            out[index * 2] = (value shr BYTE_BITS).toByte()
            out[index * 2 + 1] = value.toByte()
        }
        return listOf(out)
    }

    override fun finish(): List<ByteArray> = emptyList()

    override fun release() = Unit

    companion object {
        /** The uplink content type for PCM16. */
        const val CONTENT_TYPE = "audio/L16; rate=16000; channels=1"
        private const val BYTE_BITS = 8
        private const val FULL_SCALE = 32768f

        /** A float sample as a clamped signed 16-bit value. */
        internal fun toPcm16(sample: Float): Int =
            (sample * FULL_SCALE).roundToInt().coerceIn(Short.MIN_VALUE.toInt(), Short.MAX_VALUE.toInt())
    }
}

/**
 * An encoder of raw Opus packets from 16 kHz mono PCM16, 20 ms frames. The production one is
 * [MediaCodecOpusEncoder]; JVM tests fake it, since `MediaCodec` cannot run there.
 */
interface OpusPacketEncoder {
    /** The `OpusHead` pre-skip in 48 kHz samples. Valid once the first packet has been produced. */
    val preSkip: Int

    /** Encode [pcm]; returns the packets that are ready (possibly none). */
    fun encode(pcm: ShortArray): List<ByteArray>

    /** Flush the encoder and return the packets still inside. */
    fun finish(): List<ByteArray>

    /** Free the encoder. Safe to call more than once. */
    fun release()
}

/**
 * Ogg Opus upload encoder: an [OpusPacketEncoder] framed by an [OggOpusWriter]. Pages leave
 * [encode] as the writer flushes them (about every 100 ms).
 *
 * Arguments:
 *     packets: The raw Opus encoder.
 *     serial: The Ogg stream serial.
 */
class OggOpusUploadEncoder(
    private val packets: OpusPacketEncoder,
    private val serial: Int,
) : MacUploadEncoder {
    override val contentType: String = CONTENT_TYPE

    private val ready = ArrayList<ByteArray>()
    private var writer: OggOpusWriter? = null

    /** How many Opus packets have been framed so far. */
    var packetsEmitted: Int = 0
        private set

    override fun encode(samples: FloatArray): List<ByteArray> {
        if (samples.isEmpty()) return emptyList()
        val pcm = ShortArray(samples.size) { Pcm16Encoder.toPcm16(samples[it]).toShort() }
        return frame(packets.encode(pcm), close = false)
    }

    override fun finish(): List<ByteArray> = frame(packets.finish(), close = true)

    override fun release() = packets.release()

    private fun frame(
        encoded: List<ByteArray>,
        close: Boolean,
    ): List<ByteArray> {
        // The pre-skip is only known once the encoder has produced something, so the writer is built then.
        val out =
            writer ?: OggOpusWriter(serial = serial, preSkip = packets.preSkip) { ready += it }.also { writer = it }
        encoded.forEach {
            out.addPacket(it)
            packetsEmitted++
        }
        if (close) out.close()
        return ready.toList().also { ready.clear() }
    }

    companion object {
        /** The uplink content type for Ogg Opus. */
        const val CONTENT_TYPE = "audio/ogg; codecs=opus"
    }
}

/**
 * Picks the upload format. Opus is used when the platform has an Opus encoder and a one second
 * self-test encode produces packets; otherwise, or when the setting asks for it, PCM16. The
 * Opus self-test runs once per process (it is blocking, so call [probe] off the main thread);
 * the setting is read on every call so a toggle applies to the next capture.
 *
 * Arguments:
 *     opus: Builds a raw Opus encoder, or null when the platform has none.
 *     preferPcm16: Whether the owner forced PCM16 in Settings.
 *     serial: Supplies the Ogg serial for each stream.
 */
class MacUploadEncoderSelector(
    private val opus: (() -> OpusPacketEncoder)?,
    private val preferPcm16: () -> Boolean = { false },
    private val serial: () -> Int = { kotlin.random.Random.nextInt() },
) {
    private var opusHealth: EncoderChoice? = null

    /** The format the next capture will use, with the reason as a fixed word for the outcome log. */
    @Synchronized
    fun probe(): EncoderChoice {
        if (preferPcm16()) return EncoderChoice(UploadCodec.PCM16, "setting")
        return opusHealth ?: selfTest().also { opusHealth = it }
    }

    /** A fresh encoder for one capture, in the format [probe] chose. */
    fun create(): MacUploadEncoder =
        when (probe().codec) {
            UploadCodec.OPUS -> OggOpusUploadEncoder(checkNotNull(opus)(), serial())
            UploadCodec.PCM16 -> Pcm16Encoder()
        }

    private fun selfTest(): EncoderChoice {
        val factory = opus ?: return EncoderChoice(UploadCodec.PCM16, "no_encoder")
        val passed =
            runCatching {
                val encoder = OggOpusUploadEncoder(factory(), serial())
                try {
                    encoder.encode(selfTestTone())
                    encoder.finish()
                    encoder.packetsEmitted >= MIN_SELF_TEST_PACKETS
                } finally {
                    encoder.release()
                }
            }.getOrDefault(false)
        return if (passed) {
            EncoderChoice(UploadCodec.OPUS, "ok")
        } else {
            EncoderChoice(UploadCodec.PCM16, "self_test_failed")
        }
    }

    private fun selfTestTone() =
        FloatArray(SELF_TEST_SAMPLES) { (SELF_TEST_LEVEL * sin(2 * PI * SELF_TEST_HZ * it / SAMPLE_RATE)).toFloat() }

    private companion object {
        const val SAMPLE_RATE = 16_000
        const val SELF_TEST_SAMPLES = SAMPLE_RATE
        const val SELF_TEST_HZ = 440.0
        const val SELF_TEST_LEVEL = 0.5

        // One second of 20 ms packets is 50; DTX and encoder lag may trim some, half proves it works.
        const val MIN_SELF_TEST_PACKETS = 25
    }
}
