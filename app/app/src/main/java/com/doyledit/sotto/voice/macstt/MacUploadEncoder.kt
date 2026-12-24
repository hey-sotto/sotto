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

    /** The format and the reason the selector gave for it, for the upload's log event. */
    val choice: EncoderChoice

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

/** Why the selector chose the format it did. A closed set, so the log can carry it. */
enum class EncoderReason {
    /** Opus is on: the platform has an encoder and the self test passed. */
    OK,

    /** PCM16 was forced through the selector's `preferPcm16` hook (nothing in the app sets it). */
    SETTING,

    /** The platform lists no Opus encoder. */
    NO_ENCODER,

    /** The one second self test produced too few packets or threw. */
    SELF_TEST_FAILED,

    /** An encoder threw during a capture earlier in this process. */
    ENCODER_FAILED,

    /** The self test has not finished yet, so this capture does not wait for it. */
    PROBING,
}

/**
 * The selector's answer, for the outcome log.
 *
 * Arguments:
 *     codec: The format the phone will upload.
 *     reason: Why that format.
 */
class EncoderChoice(val codec: UploadCodec, val reason: EncoderReason)

/**
 * The documented fallback: `audio/L16; rate=16000; channels=1` (RFC 3551), big-endian samples, so
 * the phone byte-swaps what it captured. Section 12.8 of the audio contract.
 */
class Pcm16Encoder(
    override val choice: EncoderChoice = EncoderChoice(UploadCodec.PCM16, EncoderReason.NO_ENCODER),
) : MacUploadEncoder {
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
 *     choice: What the selector chose, for the log.
 */
class OggOpusUploadEncoder(
    private val packets: OpusPacketEncoder,
    private val serial: Int,
    override val choice: EncoderChoice = EncoderChoice(UploadCodec.OPUS, EncoderReason.OK),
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
 * self-test encode produces packets; otherwise, or when the setting asks for it, PCM16.
 *
 * The self test is blocking and runs once per process, from [probe], which the app calls off every
 * capture thread when it builds the graph. [create] never blocks: while the probe has not finished
 * it picks PCM16 with [EncoderReason.PROBING]. After [reportEncoderFailure] every later capture in
 * this process uses PCM16. The setting is read on every call so a toggle applies to the next capture.
 *
 * Arguments:
 *     opus: Builds a raw Opus encoder, or null when the platform has none.
 *     preferPcm16: A hook that forces PCM16 when it returns true. No Settings switch sets it.
 *     serial: Supplies the Ogg serial for each stream.
 */
class MacUploadEncoderSelector(
    private val opus: (() -> OpusPacketEncoder)?,
    private val preferPcm16: () -> Boolean = { false },
    private val serial: () -> Int = { kotlin.random.Random.nextInt() },
) {
    @Volatile private var opusHealth: EncoderChoice? = null

    @Volatile private var encoderFailed = false
    private val probeLock = Any()

    /** What the next capture would use right now. Never blocks and never runs the self test. */
    fun choice(): EncoderChoice =
        when {
            preferPcm16() -> EncoderChoice(UploadCodec.PCM16, EncoderReason.SETTING)
            encoderFailed -> EncoderChoice(UploadCodec.PCM16, EncoderReason.ENCODER_FAILED)
            opus == null -> EncoderChoice(UploadCodec.PCM16, EncoderReason.NO_ENCODER)
            else -> opusHealth ?: EncoderChoice(UploadCodec.PCM16, EncoderReason.PROBING)
        }

    /**
     * The format after the self test, which this runs on the first call. Blocking: call it off
     * the main thread and off every capture thread.
     */
    fun probe(): EncoderChoice {
        val now = choice()
        if (now.reason != EncoderReason.PROBING) return now
        return synchronized(probeLock) { opusHealth ?: selfTest().also { opusHealth = it } }
    }

    /** An encoder threw mid capture: every later capture in this process uploads PCM16. */
    fun reportEncoderFailure() {
        encoderFailed = true
    }

    /** A fresh encoder for one capture, in the format [choice] gives now. Never blocks. */
    fun create(): MacUploadEncoder {
        val picked = choice()
        return when (picked.codec) {
            UploadCodec.OPUS -> OggOpusUploadEncoder(checkNotNull(opus)(), serial(), picked)
            UploadCodec.PCM16 -> Pcm16Encoder(picked)
        }
    }

    private fun selfTest(): EncoderChoice {
        val factory = opus ?: return EncoderChoice(UploadCodec.PCM16, EncoderReason.NO_ENCODER)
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
            EncoderChoice(UploadCodec.OPUS, EncoderReason.OK)
        } else {
            EncoderChoice(UploadCodec.PCM16, EncoderReason.SELF_TEST_FAILED)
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
